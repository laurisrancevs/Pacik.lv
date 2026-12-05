import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import app
from property_sales import COMMON, HOUSE, apartment_snapshots, build_index, current_snapshots, estimate


def stream(rows):
    fp = io.StringIO()
    writer = csv.DictWriter(fp, fieldnames=sorted(COMMON | HOUSE | {"ArDistrict", "ParCadNrList"}))
    writer.writeheader()
    writer.writerows(rows)
    fp.seek(0)
    return fp


def sale(deal, **fields):
    return {
        "DeaId": deal, "ObjType": "ZE", "ArCity": "Rīga", "PurCode": "0601",
        "PurList": "0601(800)", "DeaDate": "2025-01-03", "DeaAmount": "150000",
        "ParCount": "1", "ParCadNrList": deal, "ParShareParts": "1",
        "ParNrOfShares": "1", "ParTotalArea": "800", "BuiCadNr": deal,
        "BuiUtCode": "1110", "BuiShareParts": "1", "BuiNrOfShares": "1", "BuiTotalArea": "100",
        **fields,
    }


class PropertySalesTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "sales.sqlite"
        houses = [sale(str(i)) for i in range(5)]
        houses.extend([
            sale("bundle"), sale("bundle", BuiCadNr="another"),
            sale("partial", BuiNrOfShares="2"), sale("future", DeaDate="2027-01-01"),
            sale("mixed", PurList="0601(800),0801(200)"),
        ])
        land = [sale(f"l{i}", ObjType="Z", PurCode="0600", PurList="0600(800)", DeaAmount="48000")
                for i in range(5)]
        coordinates = io.StringIO("BuiCadNr,DeaId,DdN,DdE\n" + "".join(
            f"{i},{i},56.95,24.10\n" for i in range(5)
        ))
        self.assertEqual(
            build_index(self.path, {"house": lambda: stream(houses), "land": lambda: stream(land)},
                        {"house": lambda: coordinates}),
            {"house": 6, "land": 5},
        )

    def test_house_filtering_and_distance(self):
        with closing(sqlite3.connect(self.path)) as db:
            args = (db, "house", "Rīga", "", 100, 800, "0601", date(2026, 1, 1))
            self.assertEqual(estimate(*args, coordinates=(56.95, 24.11))["estimated_value"], 150000)
            self.assertIsNone(estimate(*args, coordinates=(57.1, 24.11)))
            self.assertIsNone(estimate(*args, exclude="1"))

    def test_land_separate_and_requires_matching_purpose(self):
        with closing(sqlite3.connect(self.path)) as db:
            args = (db, "land", "Rīga", "", 800, 800)
            self.assertEqual(estimate(*args, "0600", date(2026, 1, 1))["estimated_value"], 48000)
            self.assertIsNone(estimate(*args, "0601", date(2026, 1, 1)))

    def test_invalid_refresh_preserves_existing_index(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "missing columns"):
            build_index(self.path, {"house": lambda: io.StringIO("invalid\n")})
        self.assertEqual(before, self.path.read_bytes())

    def test_snapshot_pairs_by_publication_period(self):
        names = [
            "zvb_darijumi_01012016-31012026.csv", "zvb_darijumi_01012016-31102026.csv",
            "zvb_koordinatas_01012016-31012026.csv", "zvb_koordinatas_01012016-31102026.csv",
            "zv_darijumi_01012016-31102016.csv", "zv_vertibu_zonas_un_koordinatas_01012016-31102026.csv",
        ]
        sales, coords = current_snapshots(SimpleNamespace(name=name) for name in names)
        self.assertEqual(sales["house"].name, names[1])
        self.assertEqual(coords["house"].name, names[3])
        self.assertEqual(coords["land"].name, names[5])

    def test_apartment_snapshots_prefer_newest_valid_sales_file(self):
        names = [
            "transactions/tg_darijumi_01012016-31122025.csv",
            "transactions/tg_darijumi_01012016-31012026.csv",
            "transactions/tg_darijumi_01012016-32012026.csv",
            "transactions/tg_koordinatas_01012016-31012026.csv",
        ]
        snapshots = apartment_snapshots(SimpleNamespace(name=name) for name in names)
        self.assertEqual([blob.name for blob in snapshots], [names[1], names[0]])

    def test_apartment_address_checks_locality(self):
        records = [
            {"STD": "Brīvības iela 5, Ogre, LV-5001", "KODS": "1"},
            {"STD": "Brīvības iela 5, Rīga, LV-1050", "KODS": "2"},
        ]
        with patch.object(app, "addresses", records):
            self.assertEqual(app.valuation_address("Brīvības iela 5", "Rīga")["KODS"], "2")

    def test_api_contract(self):
        client = TestClient(app.app)
        with patch.object(app, "PROPERTY_SALES_DB_PATH", str(self.path)):
            params = {"q": "Testa iela 1", "city": "Rīga", "area": 100, "property_type": "Privātmāja"}
            self.assertEqual(client.get("/valuation", params=params).status_code, 422)
            response = client.get("/valuation", params={**params, "land_area": 800})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["estimated_value"], 150000)
            params.update(area=800, property_type="Zeme", land_use_code="0600")
            self.assertEqual(client.get("/valuation", params=params).json()["estimated_value"], 48000)
            self.assertEqual(client.get("/valuation", params={**params, "area": "inf"}).status_code, 422)
