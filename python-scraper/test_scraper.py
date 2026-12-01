from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from scraper import SUPPLIER_CONFIG_PATH, build_payload, load_suppliers


class SupplierPriceTests(unittest.TestCase):
    def scrape(self, kind, html):
        supplier = next(s for s in load_suppliers() if s.config.kind == kind)
        with patch.object(supplier, "fetch_document", return_value=BeautifulSoup(html, "html.parser")):
            return supplier.get_prices()

    def test_supplier_layouts(self):
        cases = [
            ("dan_bell", "<p>150 gallons or more- $5.05 per gallon</p>"
             "<p>100 GALS. — <b>$ 5.15</b> per gallon</p>", [(100, "5.15"), (150, "5.05")]),
            ("oil_patch_fuel", "Save $50 on all 100+ Gallon Orders! "
             "<h2>$5.79/gallon</h2><p>For online orders of 150 gallons or more*</p>",
             [(150, "5.79")]),
            ("oil_patch_fuel", "$4.899 per gallon for orders of 150 gallons or more*",
             [(150, "4.90")]),
            ("all_state_fuel", "100 Gallons: $4.89 per gallon* "
             "150 Gallons or more: $4.74 per gallon* "
             "<div>150&nbsp;gallons+: <span>$</span>4.74</div> $20 OFF",
             [(100, "4.89"), (150, "4.74")]),
            ("oil_depot", "150 or More Gallons Now you can buy 150 or More Gallons "
             "$ *5.29 / per gal Buy Now 100 Gallons $ *$539.00 Buy Now", [(150, "5.29")]),
            ("oil_express_fuels", "<p>Membership $99</p><h2>$ 4.74</h2>"
             "<p>FOR 150 GALLONS OR MORE</p>", [(150, "4.74")]),
        ]
        for kind, html, expected in cases:
            with self.subTest(kind=kind, html=html):
                result = self.scrape(kind, html)
                self.assertEqual(result["prices"], [(q, Decimal(p)) for q, p in expected])
                self.assertEqual([p["price"] for p in build_payload(**result)],
                                 [float(p) for q, p in expected if q == 150])

    def test_running_supplier_reloads_edited_pattern(self):
        entries = json.loads(SUPPLIER_CONFIG_PATH.read_text())
        entry = next(item for item in entries if item["kind"] == "dan_bell")
        doc = BeautifulSoup("150 gallons $4.74. Updated quote: 150 at 5.15", "html.parser")
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "suppliers.json"
            config_path.write_text(json.dumps([entry]))
            with patch("scraper.SUPPLIER_CONFIG_PATH", config_path):
                supplier, = load_suppliers()
                with patch.object(supplier, "fetch_document", return_value=doc):
                    self.assertEqual(supplier.get_prices()["prices"], [(150, Decimal("4.74"))])
                    entry["pattern"] = r"updated quote: (?P<quantity>\d+) at (?P<price>\d+\.\d+)"
                    config_path.write_text(json.dumps([entry]))
                    self.assertEqual(supplier.get_prices()["prices"], [(150, Decimal("5.15"))])

    def test_unrelated_or_ambiguous_quotes(self):
        for kind, html in [
            ("oil_patch_fuel", "Save $50 on all 100+ Gallon Orders!"),
            ("oil_express_fuels", "$50 membership fee. Minimum delivery 150 gallons."),
            ("oil_depot", "100 gallons $539.00 Buy Now"),
            ("dan_bell", "150 gallons: $5.1234 per gallon"),
            ("all_state_fuel", "150 gallons $4.89 /gal. 150 gallons $4.74 /gal."),
        ]:
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.scrape(kind, html)
