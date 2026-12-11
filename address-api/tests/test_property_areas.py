from datetime import date, timedelta

import property_area_pages as pages
import property_areas as pa

END = date(2026, 10, 27)


class Box:
    def __init__(self, lat_min, lat_max):
        self.lat_min, self.lat_max = lat_min, lat_max

    def contains(self, lat, lon):
        return self.lat_min <= lat <= self.lat_max


NEIGHBOURHOODS = [("Mežaparks", Box(57.0, 57.1))]


def test_place_of():
    assert pa.place_of("Dambju iela 1, Brīvkalni, Babītes pag., Mārupes nov., LV-2107") == \
        ("novads", "Mārupes novads", "marupes-novads")
    assert pa.place_of("Zemītes pag., Tukuma nov.") == ("novads", "Tukuma novads", "tukuma-novads")
    assert pa.place_of("Kāpu iela 5, Jūrmala, LV-2015") == ("city", "Jūrmala", "jurmala")
    assert pa.place_of("Ezermalas iela 3, Rīga, LV-1014", 57.05, 24.1, NEIGHBOURHOODS) == \
        ("riga", "Mežaparks", "riga/mezaparks")
    assert pa.place_of("Ezermalas iela 3, Rīga, LV-1014", None, None, NEIGHBOURHOODS) is None
    assert pa.place_of("Rīga") is None


def _house(i, days_ago, price=200000, area=150.0):
    return {"date": END - timedelta(days=days_ago), "price": price, "area": area, "land_area": 1200.0,
            "unit_price": price / area, "address": "Liepu iela %d, Mārupe, Mārupes pag., Mārupes nov." % i,
            "lat": 56.9, "lon": 24.0, "year": 2005}


def _land(i, days_ago, segment, price, area):
    return {"date": END - timedelta(days=days_ago), "price": price, "area": area, "unit_price": price / area,
            "segment": segment, "address": "Ķekavas pag., Ķekavas nov.", "lat": 56.8, "lon": 24.2}


def test_house_pages_need_enough_sales_and_show_medians():
    few = [_house(i, 10) for i in range(10)]
    assert pa.build_houses(few, [])["areas"] == {}
    sales = [_house(i, 30 + i) for i in range(20)] + [_house(100 + i, 400 + i, price=180000) for i in range(16)]
    stats = pa.build_houses(sales, [])
    area = stats["areas"]["marupes-novads"]
    assert area["count_12m"] == 20 and area["median_price_12m"] == 200000
    assert area["change_pct"] == 11  # 200 000 vs 180 000 at the same area
    html = pages.house_page(area, stats["areas"], stats["end"])
    assert "Māju cenas — Mārupes novads" in html and "200 000 €" in html and 'href="/?tips=maja"' in html
    index = pages.house_index(stats["areas"], stats["end"])
    assert '/maju-cenas/marupes-novads' in index


def test_land_pages_split_by_type():
    sales = [_land(i, 20 + i, "building", 20000, 1000.0) for i in range(12)] + \
            [_land(50 + i, 40 + i, "agricultural", 30000, 30000.0) for i in range(6)]
    stats = pa.build_land(sales, [])
    area = stats["areas"]["kekavas-novads"]
    labels = [t["label"] for t in area["types"]]
    assert labels == ["Apbūves zeme", "Lauksaimniecības zeme"]
    html = pages.land_page(area, stats["areas"], stats["end"])
    assert "20 €/m²" in html and "10 000 €/ha" in html and "3,00 ha" in html
    assert '/zemes-cenas/kekavas-novads' in pages.land_index(stats["areas"], stats["end"])
