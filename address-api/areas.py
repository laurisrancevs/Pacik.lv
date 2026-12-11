"""Apartment price pages per Rīga neighbourhood (apkaime) and per town, from VZD deals.

Built once at startup from the same eligible apartment sales the valuation uses (single-flat,
whole-share deals; 300–10 000 EUR/m²). Nothing is estimated here: every figure is a median of
registered sales, and a block is shown only when it has enough sales behind it.

Rīga neighbourhood boundaries: Rīgas valstspilsētas pašvaldība, data.gov.lv dataset
`rigas_apkaimes` (CC BY 4.0), converted to `data/riga_apkaimes.json` (lat, lon rings).
Towns come from the deal address ("Rīgas iela 50, Limbaži, Limbažu nov." -> Limbaži).
"""
import json
import os
import re
import statistics
from datetime import date, timedelta

import address_search
import market

DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "riga_apkaimes.json")
MIN_DEALS_24M = 15     # an area needs this many sales in the last 24 months to get a page
MIN_GROUP = 5          # a year / era / size row needs this many sales
MIN_TREND = 20         # both 12-month windows need this many sales to show a change
ERAS = [("Pirmskara ēkas (līdz 1940)", 0, 1940), ("Staļina laika ēkas (1941–1960)", 1941, 1960),
        ("Padomju sērijveida ēkas (1961–1992)", 1961, 1992), ("Jaunie projekti (no 1993)", 1993, 3000)]
SIZES = [("līdz 40 m²", 0, 40), ("40–60 m²", 40, 60), ("60–80 m²", 60, 80), ("virs 80 m²", 80, 100000)]


def slug(name):
    return re.sub(r"\s+", "-", address_search.fold(name))


def _num(value):
    try:
        return float(str(value).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


class Polygon:
    def __init__(self, rings):
        self.rings = rings
        lats = [p[0] for ring in rings for p in ring]
        lons = [p[1] for ring in rings for p in ring]
        self.box = (min(lats), max(lats), min(lons), max(lons))

    def contains(self, lat, lon):
        if not (self.box[0] <= lat <= self.box[1] and self.box[2] <= lon <= self.box[3]):
            return False
        inside = False
        for ring in self.rings:  # even-odd over all outer rings
            j = len(ring) - 1
            for i in range(len(ring)):
                (yi, xi), (yj, xj) = ring[i], ring[j]
                if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
                    inside = not inside
                j = i
        return inside


def load_neighbourhoods(path=DATA_FILE):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return [(item["name"], Polygon(item["rings"])) for item in data["areas"]]


def _town(address):
    """'Rīgas iela 50, Limbaži, Limbažu nov., LV-4001' -> ('Limbaži', 'Limbažu nov.'); rural -> None."""
    parts = [p.strip() for p in (address or "").split(",")]
    parts = [p for p in parts if p and not re.fullmatch(r"LV-?\d{4}", p, re.IGNORECASE)]
    if len(parts) < 2 or "pag." in parts[1] or "nov." in parts[1]:
        return None
    county = next((p for p in parts[2:] if p.endswith("nov.")), "")
    return parts[1], county


def _median(values):
    return statistics.median(values) if values else None


def _stats(sales, end):
    """Figures for one area; `sales` are dicts with date, price, area, ppm2, year."""
    last12 = [s for s in sales if s["date"] > end - timedelta(days=365)]
    prev12 = [s for s in sales if end - timedelta(days=730) < s["date"] <= end - timedelta(days=365)]
    last24 = last12 + prev12
    out = {
        "count_12m": len(last12), "count_24m": len(last24),
        "median_ppm2_12m": _median([s["ppm2"] for s in last12]) if len(last12) >= MIN_GROUP else None,
        "median_price_12m": _median([s["price"] for s in last12]) if len(last12) >= MIN_GROUP else None,
        "median_area_12m": _median([s["area"] for s in last12]) if len(last12) >= MIN_GROUP else None,
        "change_pct": None, "years": [], "eras": [], "sizes": [],
    }
    if len(last12) >= MIN_TREND and len(prev12) >= MIN_TREND:
        now, before = _median([s["ppm2"] for s in last12]), _median([s["ppm2"] for s in prev12])
        out["change_pct"] = round((now / before - 1) * 100)
    by_year = {}
    for s in sales:
        by_year.setdefault(s["date"].year, []).append(s["ppm2"])
    out["years"] = [{"year": y, "median_ppm2": _median(v), "count": len(v)}
                    for y, v in sorted(by_year.items()) if len(v) >= MIN_GROUP]
    for label, lo, hi in ERAS:
        group = [s for s in last24 if s["year"] and lo <= s["year"] <= hi]
        if len(group) >= MIN_GROUP:
            out["eras"].append({"label": label, "median_ppm2": _median([s["ppm2"] for s in group]),
                                "median_price": _median([s["price"] for s in group]), "count": len(group)})
    for label, lo, hi in SIZES:
        group = [s for s in last24 if lo <= s["area"] < hi]
        if len(group) >= MIN_GROUP:
            out["sizes"].append({"label": label, "median_price": _median([s["price"] for s in group]),
                                 "median_ppm2": _median([s["ppm2"] for s in group]), "count": len(group)})
    return out


def build(transactions, locator, neighbourhoods=None):
    """{'end': date, 'areas': {path: area}} with path 'riga/teika' or 'jurmala'."""
    neighbourhoods = neighbourhoods if neighbourhoods is not None else load_neighbourhoods()
    sales = []
    for row in transactions:
        day = market._as_date(row.get("Darījuma datums_DTG"))
        price, area = _num(row.get("Darījuma summa_DTG")), _num(row.get("Dzīvokļa platība_DTG"))
        if day is None or not price or not area or price <= 0 or area <= 0 or not 300 <= price / area <= 10000:
            continue
        year = _num(row.get("(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E"))
        sales.append({"address": row.get("Adreses standartpieraksts_DTG") or "", "date": day, "price": price,
                      "area": area, "ppm2": price / area, "year": int(year) if year and 1700 < year < 2100 else None})
    if not sales:
        return {"end": None, "areas": {}}
    end = max(s["date"] for s in sales)

    groups, names, building_area = {}, {}, {}
    for s in sales:
        building = market.building_address(s["address"]).casefold()
        if ", rīga" in building + ",":
            if building not in building_area:
                position = locator.locate(s["address"]) if locator else None
                building_area[building] = next((n for n, poly in neighbourhoods
                                                if position and poly.contains(*position)), None)
            name = building_area[building]
            if name:
                key = ("riga", name)
                names[key] = {"name": name, "city": "Rīga", "county": ""}
                groups.setdefault(key, []).append(s)
            continue
        town = _town(s["address"])
        if town:
            key = ("town",) + town
            names[key] = {"name": town[0], "city": town[0], "county": town[1]}
            groups.setdefault(key, []).append(s)

    town_names = {}
    for key in groups:
        if key[0] == "town":
            town_names.setdefault(key[1], []).append(key)
    areas = {}
    for key, items in groups.items():
        stats = _stats(items, end)
        if stats["count_24m"] < MIN_DEALS_24M or stats["median_ppm2_12m"] is None:
            continue
        info = names[key]
        if key[0] == "riga":
            path, kind = "riga/" + slug(info["name"]), "riga"
        else:
            twin = len(town_names[key[1]]) > 1
            path, kind = slug(info["name"] + (" " + info["county"].replace(" nov.", "") if twin else "")), "town"
        areas[path] = dict(info, path=path, kind=kind, **stats)
    return {"end": end, "areas": areas}
