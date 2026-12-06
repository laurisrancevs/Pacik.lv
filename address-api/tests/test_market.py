from datetime import date

import market
import property_models as pm


def parse_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


ROWS = [{"STD": "Brīvības iela 95, Rīga, LV-1001", "DD_N": "56.9600", "DD_E": "24.1400"}]


def test_building_address_drops_apartment_and_postcode():
    assert market.building_address("Brīvības iela 95 - 23, Rīga, LV-1001") == "Brīvības iela 95, Rīga"
    assert market.building_address("Rīgas iela 5, Ogre, Ogres nov., LV-5001") == "Rīgas iela 5, Ogre, Ogres nov."


def test_locator_finds_apartment_sale_building():
    locator = market.AddressLocator(ROWS, parse_float)
    assert locator.locate("Brīvības iela 95 - 23, Rīga, LV-1001") == (56.96, 24.14)
    assert locator.locate("Brīvības iela 95 - 7, Rīga") == (56.96, 24.14)
    assert locator.locate("Nekur iela 1, Rīga") is None


def test_map_points_hide_apartment_numbers_and_house_addresses():
    locator = market.AddressLocator(ROWS, parse_float)
    apartment = [{"address": "Brīvības iela 95 - 23, Rīga, LV-1001", "date": "2022-04-26", "area": 55.8,
                  "price_per_m2_at_sale": 1850.0}]
    points = market.map_points(apartment, locator.locate, show_address=True)
    assert points == [{"lat": 56.96, "lon": 24.14, "address": "Brīvības iela 95, Rīga", "month": "2022-04",
                       "area": 55.8, "price_per_m2": 1850}]
    house = [{"address": "Meža iela 5, Ogre", "date": "2025-06-01", "area": 150, "unit_price": 0.456,
              "lat": 56.8, "lon": 24.6}]
    point = market.map_points(house, locator.locate, show_address=False)[0]
    assert point["address"] is None and point["price_per_m2"] == 0.46


def test_local_trend_uses_smallest_radius_with_enough_years():
    sales = []
    for year in range(2019, 2027):
        for i in range(6):
            sales.append({"lat": 56.96, "lon": 24.14, "date": date(year, 3, 1 + i), "unit_price": 1000 + 100 * (year - 2019)})
    sales.append({"lat": 57.5, "lon": 25.0, "date": date(2025, 1, 1), "unit_price": 99999})  # far away
    trend = market.local_trend(pm.GeoIndex(sales), 56.96, 24.14, date(2026, 12, 6))
    assert trend["radius_m"] == 1000
    assert [p["year"] for p in trend["points"]] == list(range(2019, 2027))
    assert trend["points"][-1] == {"year": 2026, "median_price_per_m2": 1700, "count": 6}
    assert market.local_trend(pm.GeoIndex(sales[:10]), 56.96, 24.14, date(2026, 12, 6)) is None
