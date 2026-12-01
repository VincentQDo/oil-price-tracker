# Oil Price Tracker

The Python scraper runs on your server, sends each supplier’s 150-gallon rate to the Express API, and exits. The API runs continuously on the same server and stores price history in SQLite. The Next.js dashboard on Vercel reads that API.

## Update the existing k3s scraper

The scraper runs as CronJob `oil-price-scraper-cronjob` in the `default` namespace. For a scraper-only change, the API and Vercel client can keep running.

1. After merging to `main`, wait for **Actions → Build scraper** to succeed for that commit. It publishes `ghcr.io/vincentqdo/oil-price-tracker/oil-tracker-scraper:latest`.
2. On the server, confirm the Kubernetes context, image, pull policy and active scheduled Jobs.

   ```sh
   kubectl config current-context
   kubectl -n default get cronjob oil-price-scraper-cronjob \
     -o 'custom-columns=IMAGE:.spec.jobTemplate.spec.template.spec.containers[*].image,PULL:.spec.jobTemplate.spec.template.spec.containers[*].imagePullPolicy,ACTIVE:.status.active[*].name'
   ```

   If the template uses the GHCR `latest` tag and `Always`, each new Pod checks the registry. With `IfNotPresent`, the update script’s `sudo k3s ctr images pull` refreshes the local node’s cache. On a multi-node cluster a Job may land on another node. Use `Always` with working registry access on each eligible node, or pin the published digest in the CronJob template. If you mount `suppliers.json` through a ConfigMap or host path, update that copy with the release too.

3. When no scrape is active, run your existing server update script once. It starts a real scrape using the CronJob’s environment, network settings and mounts. To launch it manually instead, use the following after the image is available. Previous Jobs can remain in place.

   ```sh
   JOB_NAME="oil-price-scraper-cronjob-manual-$(date +%s)"
   kubectl -n default create job --from=cronjob/oil-price-scraper-cronjob "$JOB_NAME"
   ```

4. Use the Job name printed by the script (or the variable above) to verify the run. If the Pod is still starting, check its status and retry the logs command.

   ```sh
   kubectl -n default logs -f "job/$JOB_NAME"
   kubectl -n default get job "$JOB_NAME"
   kubectl -n default get pods -l "job-name=$JOB_NAME" \
     -o 'custom-columns=NODE:.spec.nodeName,IMAGE_ID:.status.containerStatuses[*].imageID'
   ```

   Look for `store_success` for all five suppliers, `job_succeeded`, and a Job completion of `1/1`. For a pending or failed run, use `kubectl -n default describe pods -l "job-name=$JOB_NAME"` to inspect events. A second run on the same day can succeed while SQLite keeps the first stored price for each supplier.

## Set up the server manually

Use this example for a new Docker installation or to reconstruct a missing launcher. Commands assume a Linux server, a checkout at the release you intend to run, and an HTTPS reverse proxy running on the host. Container names, network name and host port below are examples.

**Existing database:** first identify the live mount and `DB_DIR`. The default database path in the image is `/app/data/data.db`. This command shows mounts without printing container secrets.

```sh
docker inspect --format '{{range .Mounts}}{{println .Type .Source "->" .Destination}}{{end}}' YOUR_API_CONTAINER
docker exec YOUR_API_CONTAINER printenv DB_DIR
```

An unset `DB_DIR` selects the default. Before replacing the API, take a consistent SQLite backup, for example with the SQLite CLI’s `.backup` command against the live database. Reuse the original volume or bind mount and destination. If the database lives in the container’s writable layer, stop the API and copy its data directory out before replacing it. A fresh volume starts with empty price history.

### Start the API

From the repository root, build the image. For a fresh install, create a Docker network and a persistent volume once.

```sh
docker build -t oil-tracker-api:local ./database
docker network create oil-tracker
docker volume create oil-tracker-data
```

Create a private environment file outside the checkout. Reuse the existing production key when reconnecting an existing deployment. For a fresh installation the following creates a random key. Run it only when the file does not exist.

```sh
install -d -m 700 "$HOME/.config/oil-tracker"
(umask 077; set -C; printf 'API_KEY=%s\n' "$(openssl rand -hex 32)" > "$HOME/.config/oil-tracker/api.env")
```

Start the API. It creates the database directory and runs pending migrations on startup. Configure the host’s HTTPS reverse proxy to forward the public API hostname to `127.0.0.1:8000`. A proxy running in Docker can instead reach `oil-api:8000` on the same Docker network.

```sh
docker run -d --name oil-api --restart unless-stopped \
  --network oil-tracker -p 127.0.0.1:8000:8000 \
  --env-file "$HOME/.config/oil-tracker/api.env" \
  --mount type=volume,src=oil-tracker-data,dst=/app/data \
  oil-tracker-api:local
docker logs --tail 30 oil-api
```

Check an authenticated read on the host. The file created above is shell-compatible. A fresh database returns `[]`. On an existing server, confirm that you see historical rows before starting a scrape.

```sh
( . "$HOME/.config/oil-tracker/api.env"
  curl --fail --silent --show-error -H "x-api-key: $API_KEY" \
    'http://127.0.0.1:8000/prices?limit=5'
)
```

### Run and schedule the scraper

The scraper uses the same `API_KEY`. Its `API_URL` is the API base URL, without `/prices` or a trailing slash. On the shared Docker network, the API container name resolves to the server.

```sh
SCRAPER_IMAGE=ghcr.io/vincentqdo/oil-price-tracker/oil-tracker-scraper:latest
docker pull "$SCRAPER_IMAGE"
docker run --rm --name oil-scrape --network oil-tracker \
  --env-file "$HOME/.config/oil-tracker/api.env" \
  -e API_URL=http://oil-api:8000 "$SCRAPER_IMAGE"
```

Each invocation processes all suppliers, retries failures and exits. Keep your existing scheduler. For a new installation, an example daily cron entry follows. Install it under the account that owns the environment file and has Docker access. It runs at 06:00 in the server’s cron timezone. The fixed container name prevents overlapping runs.

```cron
0 6 * * * docker run --rm --name oil-scrape --network oil-tracker --env-file "$HOME/.config/oil-tracker/api.env" -e API_URL=http://oil-api:8000 ghcr.io/vincentqdo/oil-price-tracker/oil-tracker-scraper:latest >> "$HOME/.config/oil-tracker/scraper.log" 2>&1
```

To manage supplier patterns independently of image releases, copy the release’s `python-scraper/suppliers.json` into a host config directory and add a read-only mount to the job, for example `--mount type=bind,src=/etc/oil-tracker/suppliers.json,dst=/app/suppliers.json,readonly`. Each new job sees the current file. The updated scraper also rereads the file on retries. If your editor replaces a bind-mounted file by renaming it, an already-running container can retain the previous file until recreated.

### Update the API later

Changes under `database/` on `main` trigger **Actions → Build database**. You can also run the workflow manually. Download the successful run’s **docker-image** artifact within one day, extract `image.tar`, transfer it to the server and run `docker load -i image.tar`. This loads `oil-tracker:latest`. Alternatively, build from the desired revision with the local build command above.

Record the running container’s image ID, back up SQLite, then recreate the API using your existing Docker or Compose launcher with the new image, original data mount, key, port and network. Repeat the authenticated read and confirm the historical data. For a rollback, recreate from the previous image ID. If a migration changed the schema incompatibly, recover using the pre-upgrade backup, preserving a copy of the current database first.

## Deploy the client on Vercel

Use your existing Vercel project. Under project settings, select the **Next.js** preset and set **Root Directory** to `client`. The project uses npm and defines `npm run build`.

| Vercel environment variable | Production value |
| --- | --- |
| `API_URL` | Public HTTPS base URL of your server’s API, such as `https://oil-api.example.com`. The dashboard appends `/prices`. |
| `API_KEY` | Same secret as the API container. The Next.js server sends it in the `x-api-key` header. Keep it server-side. |

Apply the settings to **Production** and any **Preview** environment that should access an API. With the Vercel Git integration enabled, push client changes to the configured production branch. For a manual deployment of a chosen revision, run `vercel link` from the repository root, select the existing project with root directory `client`, then run `vercel --prod`. After changing environment variables, create a new deployment for them to take effect.

Open `/dashboard` to verify the supplier cards and chart. The dashboard has a ten-minute revalidation interval. If prices look stale, check the API directly and compare each supplier’s date. A 401 indicates a key mismatch. If localhost works on the server but Vercel cannot load prices, check the public HTTPS endpoint, proxy routing and Vercel’s production `API_URL`.
