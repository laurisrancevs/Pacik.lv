"""Unit tests that run without Cloud Storage data (lifespan is not started)."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

import app as pacik


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("PACIK_DEBUG_ENDPOINTS", raising=False)
    pacik._rate_buckets.clear()
    return TestClient(pacik.app)  # no "with": skips the GCS download in lifespan


def test_debug_endpoints_hidden_by_default(client):
    for path in ("/transaction-sample", "/address-debug?q=abc", "/building-db-columns"):
        assert client.get(path).status_code == 404


def test_debug_endpoints_enabled_by_env(client, monkeypatch):
    monkeypatch.setenv("PACIK_DEBUG_ENDPOINTS", "1")
    monkeypatch.setattr(pacik, "transactions", [])
    assert client.get("/transaction-sample").status_code == 503  # reachable, no data loaded


def test_valuation_rate_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(pacik, "transactions", [])
    headers = {"x-forwarded-for": "203.0.113.7"}
    statuses = [client.get("/valuation?q=abc&area=50&city=R%C4%ABga", headers=headers).status_code for _ in range(31)]
    assert statuses[:30] == [503] * 30
    assert statuses[30] == 429
    other = client.get("/valuation?q=abc&area=50&city=R%C4%ABga", headers={"x-forwarded-for": "203.0.113.8"})
    assert other.status_code == 503


def _row(address, day, price, area):
    return {"Adreses standartpieraksts_DTG": address, "Darījuma datums_DTG": day,
            "Darījuma summa_DTG": str(price), "Dzīvokļa platība_DTG": str(area)}


def test_price_index_and_time_factor(monkeypatch):
    rows = [_row("Iela 1 - 1, Rīga, LV-1000", "2020-02-10", 50_000, 50) for _ in range(30)]
    rows += [_row("Iela 1 - 1, Rīga, LV-1000", "2026-04-10", 75_000, 50) for _ in range(30)]
    rows += [_row("Iela 1 - 1, Rīga, LV-1000", "2026-07-10", 75_000, 50) for _ in range(30)]
    rows += [_row("Iela 1 - 1, Rīga, LV-1000", "2021-02-10", 50_000, 50) for _ in range(5)]  # too few: skipped
    index = pacik.build_price_index(rows)
    assert index[("riga", (2020, 0))] == 1000
    assert ("riga", (2021, 0)) not in index
    monkeypatch.setattr(pacik, "price_index", index)

    as_of = date(2026, 11, 15)  # reference = Q3 and Q2 2026, both 1500/m2
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2020, 2, 1), as_of) == pytest.approx(1.5)
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2026, 8, 1), as_of) == 1.0  # inside reference window
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2021, 2, 1), as_of) == 1.0  # quarter without index
    assert pacik.time_adjustment_factor("Iela 1, Ogre, LV-5001", date(2020, 2, 1), as_of) == 1.0  # other region: no data
    # No future leakage: as of 2026-05-01 only quarters ending before Q2 2026 count; Q1 2026 is empty.
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2020, 2, 1), date(2026, 5, 1)) == 1.0


def test_time_factor_is_clamped(monkeypatch):
    monkeypatch.setattr(pacik, "price_index", {("riga", (2016, 0)): 100.0, ("riga", (2026, 2)): 5000.0, ("riga", (2026, 1)): 5000.0})
    assert pacik.time_adjustment_factor("x, Rīga, y", date(2016, 1, 5), date(2026, 11, 1)) == 2.0


# --------------------------------------------------
# HOUSES AND LAND
# --------------------------------------------------

import property_models as pm

ADDRESS_ROW = {"STD": "Meža iela 5, Ogre, Ogres nov., LV-5001", "KODS": "", "DD_N": "56.8160", "DD_E": "24.6050"}


def _sales(segment, n=12, unit=1000.0, area=150.0, land=1200.0):
    out = []
    for i in range(n):
        out.append({"id": f"{segment}{i}", "date": date(2025, 6, 1 + i), "price": unit * area, "area": area,
                    "land_area": land, "unit_price": unit, "lat": 56.8160 + i * 0.001, "lon": 24.6050,
                    "address": f"Iela {i}", "region": "other", "year": 1990.0, "wear": 30.0, "wood": False,
                    "segment": segment})
    return out


@pytest.fixture()
def models(monkeypatch):
    monkeypatch.setattr(pacik, "addresses", [ADDRESS_ROW])
    monkeypatch.setattr(pacik, "house_model", pm.HouseModel(_sales("house")))
    land = _sales("building", unit=20.0, area=1200.0) + _sales("forest", unit=0.5, area=50000.0)
    monkeypatch.setattr(pacik, "land_model", pm.LandModel(land))


def test_house_valuation(client, models):
    r = client.get("/valuation", params={"q": "Meža iela 5", "area": 150, "city": "Ogre",
                                         "property_type": "Privātmāja", "land_area": 1200})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["selection_method"] == "house_comparables_v1"
    assert body["estimated_value"] == 150_000
    assert body["estimated_min"] < body["estimated_value"] < body["estimated_max"]
    assert body["comparable_count"] == 12


def test_land_valuation_requires_type_and_marks_forest_low(client, models):
    base = {"q": "Meža iela 5", "city": "Ogre", "property_type": "Zeme"}
    assert client.get("/valuation", params={**base, "area": 1200}).json()["detail"]["code"] == "land_type_required"
    building = client.get("/valuation", params={**base, "area": 1200, "land_type": "building"}).json()
    assert building["estimated_value"] == 24_000 and building["average_price_per_ha"] == 200_000
    forest = client.get("/valuation", params={**base, "area": 50000, "land_type": "forest"}).json()
    assert forest["confidence"] == "low" and "note" in forest


def test_house_wrong_city_and_no_comparables(client, models):
    r = client.get("/valuation", params={"q": "Meža iela 5", "area": 150, "city": "Rīga", "property_type": "Privātmāja"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "address_not_found"
    r = client.get("/valuation", params={"q": "Meža iela 5", "area": 150, "city": "Ogre", "property_type": "Zeme",
                                         "land_type": "agricultural"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "insufficient_comparables"


def test_land_group_mapping():
    assert pm.land_group("0101") == "agricultural"
    assert pm.land_group("0201") == "forest"
    assert pm.land_group("0601") == "building"
    assert pm.land_group("1201") == "other"


def test_house_valuation_includes_market_context(client, models):
    body = client.get("/valuation", params={"q": "Meža iela 5", "area": 150, "city": "Ogre",
                                            "property_type": "Privātmāja"}).json()
    ctx = body["market"]
    assert ctx["target"] == {"lat": 56.816, "lon": 24.605}
    assert len(ctx["comparables"]) == 10 and all(p["address"] is None for p in ctx["comparables"])
    assert ctx["trend"] is None  # all test sales are in one year


def test_retention_endpoint_is_closed(client, monkeypatch):
    monkeypatch.delenv("RETENTION_INVOKER", raising=False)
    assert client.post("/internal/retention").status_code == 404
    monkeypatch.setenv("RETENTION_INVOKER", "scheduler@example.iam.gserviceaccount.com")
    monkeypatch.setenv("RETENTION_AUDIENCE", "https://example.run.app/internal/retention")
    assert client.post("/internal/retention").status_code == 401
    assert client.post("/internal/retention", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401


def test_apartment_unknown_address_is_not_found(client, monkeypatch):
    monkeypatch.setattr(pacik, "addresses", [ADDRESS_ROW])
    monkeypatch.setattr(pacik, "transactions", [{"Adreses standartpieraksts_DTG": "Meža iela 5 - 1, Ogre, Ogres nov., LV-5001"}])
    r = client.get("/valuation", params={"q": "Neeksistējoša iela 999", "area": 50, "city": "Rīga"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "address_not_found"


def test_security_headers_and_cors(client):
    r = client.get("/health", headers={"Origin": "https://pacik.lv"})
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["access-control-allow-origin"] == "https://pacik.lv"
    other = client.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in other.headers


# --------------------------------------------------
# PROPERTY PROFILE (VZD cadastre) ON THE RESULT PAGE
# --------------------------------------------------

def _profile_db(path):
    """A tiny made-up cadastre DB in the real schema (TEST DATA, not real properties)."""
    import sqlite3
    con = sqlite3.connect(path)
    con.executescript("""
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE buildings (nr TEXT PRIMARY KEY, varis TEXT, parcel TEXT, name TEXT, use_kind TEXT, area REAL,
                        floors INTEGER, year INTEGER, walls TEXT, deprecation TEXT, flats INTEGER);
CREATE TABLE parcels (nr TEXT PRIMARY KEY, area REAL, purpose TEXT, status TEXT);
CREATE TABLE premises (nr TEXT PRIMARY KEY, building TEXT, varis TEXT, name TEXT, floor INTEGER,
                       rooms INTEGER, area REAL);
CREATE TABLE cad_values (nr TEXT, kind TEXT, value INTEGER, date TEXT);
CREATE TABLE encumbrances (nr TEXT, code TEXT, name TEXT, area REAL, unit TEXT, since TEXT);
""")
    con.execute("INSERT INTO buildings VALUES ('74000999001001','900009','74000999001','Dzīvojamā māja',"
                "'Viena dzīvokļa mājas',180.0,2,2006,'Gāzbetona bloki','V1',1)")
    con.execute("INSERT INTO parcels VALUES ('74000999001',1500.0,'Individuālo dzīvojamo māju apbūve (1500 m²)','privāta')")
    con.executemany("INSERT INTO cad_values VALUES (?,?,?,?)", [("74000999001001", "univ", 90000, "2025-01-01"),
                                                                ("74000999001", "univ", 20000, "2025-01-01")])
    con.execute("INSERT INTO encumbrances VALUES ('74000999001','x','applūstošās teritorijas robeža',0.1,'ha','2025')")
    con.execute("INSERT INTO meta VALUES ('built_at','2026-12-08T00:00:00Z')")
    con.commit()
    con.close()
    return str(path)


def test_house_valuation_shows_register_facts(client, models, monkeypatch, tmp_path):
    import property_profile
    monkeypatch.setattr(property_profile, "DB_PATH", _profile_db(tmp_path / "c.db"))
    monkeypatch.setattr(pacik, "addresses", [dict(ADDRESS_ROW, KODS="900009")])
    monkeypatch.setattr(pacik, "get_building_by_varis_code", lambda code: None)  # the model's own lookup
    body = client.get("/valuation", params={"q": "Meža iela 5", "area": 120, "city": "Ogre",
                                            "property_type": "Privātmāja", "land_area": 1200}).json()
    prof = body["property_profile"]
    assert prof["building"] == {"year": 2006, "floors": 2, "area": 180.0, "walls": "Gāzbetona bloki", "flats": 1}
    assert prof["parcel"] == {"area": 1500.0, "purpose": "Individuālo dzīvojamo māju apbūve"}
    assert prof["cadastral_value"]["value"] == 110000
    assert "Applūstošā teritorijā" in prof["notes"]
    assert pacik.short_restriction("teritorija ap kultūras pieminekli, kas atbilstoši UNESCO Konvencijai ... aizsargjoslas") == "UNESCO pasaules mantojuma aizsardzības zonā"
    assert any("kadastrā 180 m²" in n for n in prof["notes"]) and any("kadastrā 1500 m²" in n for n in prof["notes"])
    assert "_varis_code" not in body


def test_profile_missing_file_never_breaks_valuation(client, models, monkeypatch, tmp_path):
    import property_profile
    monkeypatch.setattr(property_profile, "DB_PATH", str(tmp_path / "missing.db"))
    body = client.get("/valuation", params={"q": "Meža iela 5", "area": 150, "city": "Ogre",
                                            "property_type": "Privātmāja"}).json()
    assert body["estimated_value"] == 150_000 and body["property_profile"] is None


def test_robots_and_sitemap_are_served(client):
    robots = client.get("/robots.txt")
    assert robots.status_code == 200 and "Sitemap: https://pacik.lv/sitemap.xml" in robots.text
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200 and "<loc>https://pacik.lv/privatums</loc>" in sitemap.text
    assert sitemap.headers["cache-control"] == "no-store"  # price pages not loaded: never cached at the CDN


# --------------------------------------------------
# FLAT NUMBERS (flats.db)
# --------------------------------------------------

def _flats_db(path):
    """A tiny made-up flats.db in the real schema (TEST DATA, not real properties)."""
    import sqlite3
    import build_flats_db
    con = sqlite3.connect(path)
    con.executescript(build_flats_db.SCHEMA)
    con.executemany("INSERT INTO flats VALUES (?,?,?,?,?,?,?,?,?)", [
        ("900101", "900009", "2", "00002", "Test iela 1 - 2, Ogre", "74000999001001002", 61.5, 1, 4),
        ("900100", "900009", "1", "00001", "Test iela 1 - 1, Ogre", "74000999001001001", 40.0, 1, 3),
        ("900200", "900010", "1", "00001", "Test iela 3 - 1, Ogre", None, None, None, None),
    ])
    con.commit()
    con.close()
    return str(path)


def test_flats_endpoint_lists_flats_in_order(client, monkeypatch, tmp_path):
    import flats
    monkeypatch.setattr(flats, "DB_PATH", _flats_db(tmp_path / "f.db"))
    body = client.get("/flats", params={"building": "900009"}).json()
    assert body["available"] is True
    assert [f["number"] for f in body["flats"]] == ["1", "2"]
    assert body["flats"][1] == {"code": "900101", "number": "2", "address": "Test iela 1 - 2, Ogre",
                                "area": 61.5, "floor": 1, "premises": 4}
    assert client.get("/flats", params={"building": "123456"}).json()["flats"] == []
    assert client.get("/flats", params={"building": "12ab56"}).status_code == 422


def test_flats_endpoint_without_data_file(client, monkeypatch, tmp_path):
    import flats
    monkeypatch.setattr(flats, "DB_PATH", str(tmp_path / "missing.db"))
    body = client.get("/flats", params={"building": "900009"}).json()
    assert body == {"building": "900009", "available": False, "flats": []}


def test_picked_flat_is_used_for_register_facts(monkeypatch, tmp_path):
    import flats
    import property_profile
    monkeypatch.setattr(flats, "DB_PATH", _flats_db(tmp_path / "f.db"))
    db = _profile_db(tmp_path / "c.db")
    import sqlite3
    con = sqlite3.connect(db)
    # Two flats with the same area: an area match alone cannot tell them apart.
    con.executemany("INSERT INTO premises VALUES (?,?,?,?,?,?,?)", [
        ("74000999001001001", "74000999001001", "900100", "Dzīvoklis", 1, 3, 61.0),
        ("74000999001001002", "74000999001001", "900101", "Dzīvoklis", 2, 4, 61.5)])
    con.commit()
    con.close()
    monkeypatch.setattr(property_profile, "DB_PATH", db)
    assert pacik.public_profile("900009", "apartment", 61).get("flat") is None  # ambiguous by area
    premise = pacik.flat_premise("900101", "900009")
    assert premise == "74000999001001002"
    prof = pacik.public_profile("900009", "apartment", 61, premise_nr=premise)
    assert prof["flat"] == {"area": 61.5, "floor": 2, "rooms": 4}
    assert pacik.flat_premise("900200", "900009") is None  # a flat of another building is ignored
    assert pacik.flat_premise(None, "900009") is None


def test_picked_flat_in_second_building_at_same_address(monkeypatch, tmp_path):
    import sqlite3
    import property_profile
    db = _profile_db(tmp_path / "c.db")
    con = sqlite3.connect(db)
    # A larger living building at the same address would be picked by default (TEST DATA).
    con.execute("INSERT INTO buildings VALUES ('74000999001002','900009','74000999001','Dzīvojamā ēka',"
                "'Triju vai vairāku dzīvokļu mājas',900.0,5,1938,'Ķieģeļu mūris','V2',20)")
    con.execute("INSERT INTO buildings VALUES ('74000888001001','800008','74000888001','Dzīvojamā ēka',"
                "'Triju vai vairāku dzīvokļu mājas',500.0,5,1960,'x','V2',10)")
    con.executemany("INSERT INTO premises VALUES (?,?,?,?,?,?,?)", [
        ("74000999001001005", "74000999001001", "900105", "Dzīvoklis", 2, 3, 70.0),
        ("74000888001001001", "74000888001001", "800101", "Dzīvoklis", 1, 2, 70.0)])
    con.commit()
    con.close()
    monkeypatch.setattr(property_profile, "DB_PATH", db)
    p = property_profile.profile("900009", "apartment", area=70, premise_nr="74000999001001005")
    assert p["building"]["nr"] == "74000999001001" and p["flat"]["nr"] == "74000999001001005"
    # A premise of a building at another address is ignored (falls back to the default building).
    p = property_profile.profile("900009", "apartment", area=70, premise_nr="74000888001001001")
    assert p["building"]["nr"] == "74000999001002" and "flat" not in p


def test_search_suggests_flats_when_a_flat_number_is_typed(client, monkeypatch, tmp_path):
    import flats
    import address_search
    monkeypatch.setattr(flats, "DB_PATH", _flats_db(tmp_path / "f.db"))
    rows = [{"STD": "Test iela 1, Ogre", "KODS": "900009"}, {"STD": "Test iela 3, Ogre", "KODS": "900010"}]
    monkeypatch.setattr(pacik, "addresses", rows)
    monkeypatch.setattr(pacik, "address_index", address_search.AddressSearch(rows))
    results = client.get("/search", params={"q": "Test iela 1-2"}).json()["results"]
    assert results[0] == {"address": "Test iela 1 - 2, Ogre", "object_code": "900009",
                          "building_address": "Test iela 1, Ogre", "flat_code": "900101", "flat_number": "2",
                          "area": 61.5, "floor": 1}
    assert results[1]["address"] == "Test iela 1, Ogre"  # the building itself stays pickable
    every = client.get("/search", params={"q": "Test iela 1 dz."}).json()["results"]
    assert [r.get("flat_number") for r in every][:2] == ["1", "2"]
    plain = client.get("/search", params={"q": "Test iela 1"}).json()["results"]
    assert all("flat_code" not in r for r in plain)


# --------------------------------------------------
# APARTMENT PRICE PAGES (/dzivoklu-cenas)
# --------------------------------------------------

def _area_rows():
    """Made-up apartment sales (TEST DATA): 20 in a test neighbourhood of Rīga, 20 in a town."""
    rows = []
    for i in range(20):
        rows.append({"Adreses standartpieraksts_DTG": f"Testa iela {i} - 1, Rīga, LV-1000", "Darījuma summa_DTG": str(100_000 + i * 1000),
                     "Dzīvokļa platība_DTG": "50", "Darījuma datums_DTG": f"2026-0{1 + i % 9}-15",
                     "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E": "1935"})
        rows.append({"Adreses standartpieraksts_DTG": f"Meža iela {i} - 2, Testciems, Testa nov., LV-2000", "Darījuma summa_DTG": "60000",
                     "Dzīvokļa platība_DTG": "60", "Darījuma datums_DTG": f"2025-1{i % 3}-10",
                     "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E": "1975"})
    return rows


class _Locator:
    def locate(self, address):
        return (56.95, 24.10) if "Rīga" in address else None


def test_area_stats_and_pages(client, monkeypatch):
    import areas
    square = [("Testa apkaime", areas.Polygon([[[56.9, 24.0], [57.0, 24.0], [57.0, 24.2], [56.9, 24.2]]]))]
    stats = areas.build(_area_rows(), _Locator(), square)
    assert set(stats["areas"]) == {"riga/testa-apkaime", "testciems"}
    teika = stats["areas"]["riga/testa-apkaime"]
    assert teika["count_12m"] == 20 and teika["median_ppm2_12m"] == pytest.approx(2190)
    assert teika["eras"][0]["label"].startswith("Pirmskara") and teika["sizes"][0]["label"] == "40–60 m²"
    monkeypatch.setattr(pacik, "area_stats", stats)
    page = client.get("/dzivoklu-cenas/riga/testa-apkaime")
    assert page.status_code == 200 and "Dzīvokļu cenas — Testa apkaime, Rīga" in page.text
    assert "2 190 €/m²" in page.text and "/dzivoklu-cenas/testciems" in page.text
    assert client.get("/dzivoklu-cenas").status_code == 200
    assert client.get("/dzivoklu-cenas/nav-tadas").status_code == 404
    sitemap = client.get("/sitemap.xml").text
    assert "https://pacik.lv/dzivoklu-cenas/riga/testa-apkaime" in sitemap and sitemap.strip().endswith("</urlset>")


def test_neighbourhood_file_and_polygon():
    import areas
    hoods = dict(areas.load_neighbourhoods())
    assert len(hoods) == 58
    assert hoods["Centrs"].contains(56.9515, 24.1133)  # Brīvības piemineklis
    assert hoods["Teika"].contains(56.975, 24.165) and not hoods["Centrs"].contains(56.975, 24.165)


def test_consent_script_and_privacy_section():
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = open(os.path.join(root, "consent.js"), encoding="utf-8").read()
    # Google's tag is only injected by load(), which runs after "Piekrītu" or a stored "granted".
    assert script.count("googletagmanager.com") == 1 and 'save("granted")' in script and 'save("denied")' in script
    page = open(os.path.join(root, "index.html"), encoding="utf-8").read()
    assert '<script src="/consent.js?v=' in page and "googletagmanager" not in page
    assert 'id="sikdatnes"' in open(os.path.join(root, "privatums.html"), encoding="utf-8").read()


def test_russian_and_english_home_pages(client, monkeypatch):
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    monkeypatch.setattr(pacik, "INDEX_PATH", os.path.join(root, "index.html"))
    lv = client.get("/").text
    assert '<html lang="lv">' in lv and 'hreflang="ru" href="https://pacik.lv/ru"' in lv
    for lang, word in (("ru", "Бесплатная оценка"), ("en", "Free apartment")):
        page = client.get(f"/{lang}").text
        assert f'<html lang="{lang}">' in page
        assert f'<link rel="canonical" href="https://pacik.lv/{lang}">' in page
        assert word in page.split("</title>")[0]
        assert '<script src="/i18n.js?v=' in page
    # Stored values stay Latvian: the sale answers and property types are not wrapped for translation.
    assert "answerSale(this, 'Vēlos pārdot tuvākajā laikā')" in lv
    assert 'value="Dzīvoklis"' in lv


def test_i18n_dictionary_covers_sale_answers():
    import os, re, json
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "i18n.js"), encoding="utf-8").read()
    entries = dict((json.loads('"' + k + '"'), (ru, en)) for k, ru, en in
                   re.findall(r'^\s*"((?:[^"\\]|\\.)*)":\s*\["((?:[^"\\]|\\.)*)",\s*"((?:[^"\\]|\\.)*)"\]', src, re.M))
    for answer in ("Tikai interesējos", "Apsveru pārdošanu tuvāko 3–6 mēnešu laikā", "Vēlos pārdot tuvākajā laikā",
                   "Pieteikt bezmaksas apskati", "Uzzināt īpašuma vērtību"):
        assert answer in entries and all(entries[answer])


def test_house_and_land_price_routes(client, monkeypatch):
    from datetime import date, timedelta
    import property_areas
    end = date(2026, 10, 27)
    houses = [{"date": end - timedelta(days=10 + i), "price": 150000, "area": 120.0, "land_area": 1000.0,
               "unit_price": 1250.0, "address": "Ozolu iela 1, Ādaži, Ādažu pag., Ādažu nov.", "lat": 57.0,
               "lon": 24.3, "year": 2000} for i in range(16)]
    land = [{"date": end - timedelta(days=10 + i), "price": 20000, "area": 1000.0, "unit_price": 20.0,
             "segment": "building", "address": "Ādažu pag., Ādažu nov.", "lat": 57.0, "lon": 24.3} for i in range(16)]
    monkeypatch.setattr(pacik, "house_area_stats", property_areas.build_houses(houses, []))
    monkeypatch.setattr(pacik, "land_area_stats", property_areas.build_land(land, []))
    assert "Ādažu novads" in client.get("/maju-cenas").text
    assert "150 000 €" in client.get("/maju-cenas/adazu-novads").text
    assert "20 €/m²" in client.get("/zemes-cenas/adazu-novads").text
    assert client.get("/zemes-cenas/nav-tadas").status_code == 404
    sitemap = client.get("/sitemap.xml").text
    assert "https://pacik.lv/maju-cenas/adazu-novads" in sitemap and "https://pacik.lv/zemes-cenas" in sitemap
