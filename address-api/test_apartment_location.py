from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

import app


class ApartmentLocationTests(TestCase):
    def setUp(self):
        self.addresses = [
            {"STD": "Skolas iela 5, Rīga, LV-1010", "KODS": "riga"},
            {"STD": "Skolas iela 5, Liepāja, LV-3401", "KODS": "liepaja"},
        ]
        self.riga = (300000, 500000)
        self.liepaja = (250000, 350000)
        self.sales = [
            {
                "Adreses standartpieraksts_DTG": f"Skolas iela 5 - {unit}, {city}",
                "Darījuma summa_DTG": str(price + unit * 1000),
                "Dzīvokļa platība_DTG": "50",
                "Darījuma datums_DTG": "2025-01-15",
            }
            for city, price in (("Rīga", 100000), ("Liepāja", 50000))
            for unit in range(1, 4)
        ]
        self.enterContext(patch.multiple(
            app,
            addresses=self.addresses,
            transactions=self.sales,
            address_coordinates={
                self.addresses[0]["STD"].casefold(): self.riga,
                self.addresses[1]["STD"].casefold(): self.liepaja,
            },
            ss_listings=[],
        ))
        self.building = self.enterContext(patch.object(
            app, "get_building_by_varis_code", return_value={"building_name": "Dzīvojamā ēka"}
        ))
        self.enterContext(patch.object(app, "get_cadastre_records", return_value=[]))

    def test_building_and_comparables_follow_requested_city(self):
        result = app.valuation("Skolas iela 5", 50, "Liepāja", "Dzīvoklis")
        self.building.assert_called_once_with("liepaja")
        self.assertEqual(result["target_coordinates"], {"x": self.liepaja[0], "y": self.liepaja[1]})
        self.assertEqual(result["building_comparable_count"], 3)
        self.assertEqual(result["estimated_value"], 52000)

    def test_locality_substring_does_not_match_another_city(self):
        with self.assertRaises(HTTPException) as raised:
            app.valuation("Skolas iela 5", 50, "Rīg", "Dzīvoklis")
        self.assertEqual(raised.exception.detail["code"], "insufficient_comparables")
        self.building.assert_not_called()
