"""House and land price pages per Rīga neighbourhood, municipality (novads) and state city, from VZD deals.

Uses exactly the sales the house and land models use (property_models.load_house_sales /
load_land_sales: whole-share, single-parcel, arm's-length filters). Nothing is estimated:
every figure is a median of registered sales, and a block is shown only with enough sales.
"""
import re
import statistics
from datetime import timedelta

from areas import slug

MIN_DEALS_24M = 15   # an area needs this many sales in the last 24 months to get a page
MIN_GROUP = 5        # a table row / card needs this many sales
MIN_TREND = 15       # both 12-month windows need this many sales to show a change

HOUSE_SIZES = [("līdz 100 m²", 0, 100), ("100–150 m²", 100, 150), ("150–200 m²", 150, 200), ("virs 200 m²", 200, 100000)]
HOUSE_ERAS = [("Celtas līdz 1940", 0, 1940), ("1941–1990", 1941, 1990), ("1991–2010", 1991, 2010), ("No 2011", 2011, 3000)]
LAND_TYPES = [("building", "Apbūves zeme", "m2"), ("agricultural", "Lauksaimniecības zeme", "ha"),
              ("forest", "Meža zeme", "ha"), ("other", "Cita zeme", "m2")]


def place_of(address, lat=None, lon=None, neighbourhoods=()):
    """(kind, name, path) or None. Rīga -> neighbourhood; '..., X pag., Mārupes nov.' -> municipality; else city."""
    parts = [p.strip() for p in (address or "").split(",")]
    parts = [p for p in parts if p and not re.fullmatch(r"LV-?\d{4}", p, re.IGNORECASE)]
    if len(parts) < 2:
        return None
    if any(p.casefold() == "rīga" for p in parts[1:]):
        if lat is None or lon is None:
            return None
        name = next((n for n, poly in neighbourhoods if poly.contains(lat, lon)), None)
        return ("riga", name, "riga/" + slug(name)) if name else None
    county = next((p for p in parts[1:] if p.endswith(" nov.")), None)
    if county:
        name = county[:-len(" nov.")] + " novads"
        return "novads", name, slug(name)
    city = parts[-1]
    if "pag." in city or "nov." in city or any(ch.isdigit() for ch in city):
        return None
    return "city", city, slug(city)


def title_of(area):
    return area["name"] + (", Rīga" if area["kind"] == "riga" else "")


def _median(values):
    return statistics.median(values) if values else None


def _windows(sales, end):
    last12 = [s for s in sales if s["date"] > end - timedelta(days=365)]
    prev12 = [s for s in sales if end - timedelta(days=730) < s["date"] <= end - timedelta(days=365)]
    return last12, prev12


def _change(last12, prev12, key):
    if len(last12) >= MIN_TREND and len(prev12) >= MIN_TREND:
        before = _median([s[key] for s in prev12])
        if before:
            return round((_median([s[key] for s in last12]) / before - 1) * 100)
    return None


def _years(sales, key, scale=1.0):
    by_year = {}
    for s in sales:
        by_year.setdefault(s["date"].year, []).append(s[key] * scale)
    return [{"year": y, "median": _median(v), "count": len(v)} for y, v in sorted(by_year.items()) if len(v) >= MIN_GROUP]


def house_stats(sales, end):
    last12, prev12 = _windows(sales, end)
    last24 = last12 + prev12
    if len(last24) < MIN_DEALS_24M or len(last12) < MIN_GROUP:
        return None
    out = {
        "count_12m": len(last12), "count_24m": len(last24),
        "median_price_12m": _median([s["price"] for s in last12]),
        "median_ppm2_12m": _median([s["unit_price"] for s in last12]),
        "median_area_12m": _median([s["area"] for s in last12]),
        "median_land_12m": _median([s["land_area"] for s in last12]),
        "change_pct": _change(last12, prev12, "unit_price"),
        "years": _years(sales, "unit_price"), "sizes": [], "eras": [],
    }
    for label, lo, hi in HOUSE_SIZES:
        group = [s for s in last24 if lo <= s["area"] < hi]
        if len(group) >= MIN_GROUP:
            out["sizes"].append({"label": label, "median_price": _median([s["price"] for s in group]),
                                 "median_ppm2": _median([s["unit_price"] for s in group]), "count": len(group)})
    for label, lo, hi in HOUSE_ERAS:
        group = [s for s in last24 if s.get("year") and lo <= s["year"] <= hi]
        if len(group) >= MIN_GROUP:
            out["eras"].append({"label": label, "median_price": _median([s["price"] for s in group]),
                                "median_ppm2": _median([s["unit_price"] for s in group]), "count": len(group)})
    return out


def land_stats(sales, end):
    last12, prev12 = _windows(sales, end)
    last24 = last12 + prev12
    if len(last24) < MIN_DEALS_24M:
        return None
    out = {"count_12m": len(last12), "count_24m": len(last24), "types": [], "building_years": [],
           "building_change_pct": None}
    for key, label, unit in LAND_TYPES:
        group = [s for s in last24 if s["segment"] == key]
        if len(group) < MIN_GROUP:
            continue
        scale = 10000 if unit == "ha" else 1
        out["types"].append({"key": key, "label": label, "unit": unit, "count": len(group),
                             "median_unit": _median([s["unit_price"] * scale for s in group]),
                             "median_price": _median([s["price"] for s in group]),
                             "median_area": _median([s["area"] for s in group])})
    if not out["types"]:
        return None
    building = [s for s in sales if s["segment"] == "building"]
    out["building_years"] = _years(building, "unit_price")
    b12, b_prev = _windows(building, end)
    out["building_change_pct"] = _change(b12, b_prev, "unit_price")
    return out


def build(sales, stats_fn, neighbourhoods):
    """{'end': date, 'areas': {path: area}} for one property kind."""
    if not sales:
        return {"end": None, "areas": {}}
    end = max(s["date"] for s in sales)
    groups, info = {}, {}
    for s in sales:
        place = place_of(s.get("address"), s.get("lat"), s.get("lon"), neighbourhoods)
        if place:
            groups.setdefault(place[2], []).append(s)
            info[place[2]] = {"kind": place[0], "name": place[1], "path": place[2]}
    areas = {}
    for path, items in groups.items():
        stats = stats_fn(items, end)
        if stats:
            areas[path] = dict(info[path], **stats)
    return {"end": end, "areas": areas}


def build_houses(sales, neighbourhoods):
    return build(sales, house_stats, neighbourhoods)


def build_land(sales, neighbourhoods):
    return build(sales, land_stats, neighbourhoods)
