"""House and land valuation from VZD open transaction data.

Data (CC BY 4.0, VZD via data.gov.lv):
- zvb_darijumi_*.csv: deals of land with buildings, one row per building.
- zvb_koordinatas_*.csv: building coordinates per deal (DdN/DdE, WGS84).
- zv_darijumi_*.csv: deals of land without buildings.
- zv_vertibu_zonas_un_koordinatas_*.csv: parcel coordinates per deal.

Coordinates: the files disagree on which LKS-92 axis is X, so distances are
computed from WGS84 latitude/longitude (DdN/DdE, DD_N/DD_E in aw_eka.csv).

Both models are comparable-sales models: nearby similar sales registered before
the valuation date, time-adjusted with a quarterly price index per segment and
region, combined with a weighted median of the unit price.
"""
import csv
import math
import statistics
from collections import defaultdict
from datetime import date, datetime

# Single-dwelling and two-dwelling houses (NĪVKIS building use codes).
HOUSE_USE_CODES = {"1110", "1121"}
# Sellers whose deals are usually not arm's-length market sales (privatisation, auctions).
NON_MARKET_SELLERS = ("pašvaldība", "valsts")

LAND_GROUPS = {
    "building": "Apbūves zeme",
    "agricultural": "Lauksaimniecības zeme",
    "forest": "Meža zeme",
    "other": "Cita zeme",
}


def land_group(purpose_code):
    """Map the main NĪLM purpose code of a parcel to a valuation segment."""
    code = (purpose_code or "").strip()
    if code.startswith("01"):
        return "agricultural"
    if code.startswith("02"):
        return "forest"
    if code[:2] in {"06", "07", "08", "09", "10"}:
        return "building"
    return "other"


def _num(value):
    try:
        return float(str(value).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


def _date(value):
    try:
        return datetime.strptime((value or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _region(address):
    return "riga" if ", rīga," in f", {(address or '').casefold()}," or (address or "").casefold().strip() == "rīga" else "other"


def distance_m(lat1, lon1, lat2, lon2):
    """Equirectangular distance; accurate to well under 1% within Latvia at < 100 km."""
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return 6371000.0 * math.hypot(x, y)


class GeoIndex:
    """Grid index (~5.5 km cells) for radius queries over sales."""

    CELL_LAT = 0.05
    CELL_LON = 0.085

    def __init__(self, items):
        self.cells = defaultdict(list)
        for item in items:
            self.cells[(int(item["lat"] // self.CELL_LAT), int(item["lon"] // self.CELL_LON))].append(item)

    def within(self, lat, lon, radius_m):
        reach_lat = int(radius_m / 5500) + 1
        reach_lon = int(radius_m / (0.085 * 111320 * math.cos(math.radians(lat)))) + 1
        cy, cx = int(lat // self.CELL_LAT), int(lon // self.CELL_LON)
        for dy in range(-reach_lat, reach_lat + 1):
            for dx in range(-reach_lon, reach_lon + 1):
                for item in self.cells.get((cy + dy, cx + dx), ()):
                    d = distance_m(lat, lon, item["lat"], item["lon"])
                    if d <= radius_m:
                        yield d, item


# --------------------------------------------------
# LOADING
# --------------------------------------------------

def _non_market(row):
    seller = (row.get("PrevPersType", "") or "").casefold()
    return any(marker in seller for marker in NON_MARKET_SELLERS)


def wear_percent(value):
    """VZD physical wear: a percentage (0-100) or an older class V1..V5. 0 / empty = unknown."""
    text = (value or "").strip().upper()
    if text.startswith("V") and text[1:].isdigit():
        return {1: 10.0, 2: 30.0, 3: 50.0, 4: 70.0, 5: 90.0}.get(int(text[1:]))
    number = _num(text)
    return number if number and 0 < number <= 100 else None


def load_address_latlon(stream):
    """aw_eka.csv: standardised address (casefolded) -> (lat, lon)."""
    out = {}
    for row in csv.DictReader(stream):
        lat, lon = _num(row.get("DD_N")), _num(row.get("DD_E"))
        std = (row.get("STD") or "").casefold().strip()
        if std and lat and lon:
            out[std] = (lat, lon)
    return out


def load_house_sales(deal_stream, coord_stream, address_latlon=None):
    """Whole-share sales of one parcel with exactly one house (plus any ancillary buildings).

    VZD publishes no building coordinates for Rīga houses, so the sale address is
    looked up in the address register (aw_eka) when the deal coordinate is missing.
    """
    address_latlon = address_latlon or {}
    coords = {}
    for row in csv.DictReader(coord_stream):
        lat, lon = _num(row.get("DdN")), _num(row.get("DdE"))
        if lat and lon:
            coords[(row["DeaId"], row["BuiCadNr"])] = (lat, lon)
    needed = ("BuiUtCode", "ParCount", "ParShareParts", "ParNrOfShares", "BuiShareParts", "BuiNrOfShares",
              "PrevPersType", "DeaAmount", "BuiTotalArea", "ParTotalArea", "DeaDate", "BuiCadNr", "Std",
              "ArCity", "BuiExploitYear", "Deprecation", "MaterialKind")
    by_deal = defaultdict(list)
    for row in csv.DictReader(deal_stream):
        # Keep only house rows (and a count of the rest) to bound memory at service start.
        if row["BuiUtCode"] in HOUSE_USE_CODES:
            by_deal[row["DeaId"]].append({k: row.get(k, "") for k in needed})
    sales = []
    for deal_id, rows in by_deal.items():
        houses = [r for r in rows if r["BuiUtCode"] in HOUSE_USE_CODES]
        if len(houses) != 1:
            continue
        h = houses[0]
        if not (h["ParCount"] == "1" and h["ParShareParts"] == "1" and h["ParNrOfShares"] == "1"
                and h["BuiShareParts"] == "1" and h["BuiNrOfShares"] == "1"):
            continue
        if _non_market(h):
            continue
        price, house_area, land_area = _num(h["DeaAmount"]), _num(h["BuiTotalArea"]), _num(h["ParTotalArea"])
        sale_date = _date(h["DeaDate"])
        position = coords.get((deal_id, h["BuiCadNr"])) or address_latlon.get((h["Std"] or "").casefold().strip())
        if not (price and house_area and land_area and sale_date and position):
            continue
        unit = price / house_area
        if price < 3000 or not 30 <= house_area <= 1500 or not 40 <= unit <= 8000:
            continue
        sales.append({
            "id": deal_id, "date": sale_date, "price": price, "area": house_area, "land_area": land_area,
            "unit_price": unit, "lat": position[0], "lon": position[1], "address": h["Std"],
            "region": _region(h["ArCity"] or h["Std"]),
            "year": _num(h["BuiExploitYear"]),
            "wear": wear_percent(h["Deprecation"]),
            "wood": "koka" in (h["MaterialKind"] or "").casefold(),
            "segment": "house",
        })
    return sales


def load_land_sales(deal_stream, coord_stream):
    """Whole-share sales of a single parcel without buildings."""
    coords = {}
    for row in csv.DictReader(coord_stream):
        lat, lon = _num(row.get("DdN")), _num(row.get("DdE"))
        if lat and lon:
            coords[row["DeaId"]] = (lat, lon)
    seen = set()
    sales = []
    for row in csv.DictReader(deal_stream):
        deal_id = row["DeaId"]
        if deal_id in seen:  # multi-row deals are bundles; skip both rows
            sales = [s for s in sales if s["id"] != deal_id]
            continue
        seen.add(deal_id)
        if not (row["ParCount"] == "1" and row["ParShareParts"] == "1" and row["ParNrOfShares"] == "1"):
            continue
        if _non_market(row):
            continue
        price, area, sale_date, position = _num(row["DeaAmount"]), _num(row["ParTotalArea"]), _date(row["DeaDate"]), coords.get(deal_id)
        if not (price and area and sale_date and position) or price < 300 or area < 100:
            continue
        unit = price / area
        if not 0.005 <= unit <= 600:
            continue
        sales.append({
            "id": deal_id, "date": sale_date, "price": price, "area": area, "unit_price": unit,
            "lat": position[0], "lon": position[1], "address": row["Std"],
            "region": _region(row["ArCity"] or row["Std"]), "segment": land_group(row["PurCode"]),
        })
    return sales


# --------------------------------------------------
# TIME INDEX
# --------------------------------------------------

def _quarter(day):
    return (day.year, (day.month - 1) // 3)


def _prev_quarter(q):
    return (q[0] - 1, 3) if q[1] == 0 else (q[0], q[1] - 1)


def build_unit_price_index(sales, min_sales=25):
    buckets = defaultdict(list)
    for s in sales:
        buckets[(s["segment"], s["region"], _quarter(s["date"]))].append(s["unit_price"])
    return {k: statistics.median(v) for k, v in buckets.items() if len(v) >= min_sales}


def time_factor(index, segment, region, sale_date, as_of, bounds=(0.6, 2.0)):
    """Smoothed (4-quarter) index ratio from the sale quarter to the last completed quarters."""
    def level(end_quarter):
        values, q = [], end_quarter
        for _ in range(4):
            if (segment, region, q) in index:
                values.append(index[(segment, region, q)])
            q = _prev_quarter(q)
        return statistics.median(values) if len(values) >= 2 else None

    reference_end = _prev_quarter(_quarter(as_of))
    sale_q = _quarter(sale_date)
    if sale_q > _prev_quarter(_prev_quarter(reference_end)):
        return 1.0
    ref, past = level(reference_end), level(sale_q)
    if not ref or not past:
        return 1.0
    return max(bounds[0], min(bounds[1], ref / past))


# --------------------------------------------------
# VALUATION
# --------------------------------------------------

def _weighted_median(pairs):
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    acc = 0.0
    for value, weight in pairs:
        acc += weight
        if acc >= total / 2:
            return value
    return pairs[-1][0]


def _recency(sale_date, as_of):
    months = max(0, (as_of - sale_date).days) / 30.4375
    return 1.0 if months <= 12 else 0.85 if months <= 24 else 0.7 if months <= 48 else 0.5


class ComparableValuer:
    """Shared ring search + weighted median engine for houses and land."""

    SLOPE_BOUNDS = (-0.9, 0.1)

    def __init__(self, sales, rings, min_comparables=5, max_comparables=25, default_slope=-0.3):
        self.default_slope = default_slope
        self.index = GeoIndex(sales)
        self.price_index = build_unit_price_index(sales)
        self.rings = rings
        self.min_comparables = min_comparables
        self.max_comparables = max_comparables
        self.count = len(sales)

    def _size_slope(self, scored):
        points = [(math.log(s[2]["area"]), math.log(s[3]), s[0]) for s in scored if s[2]["area"] > 0 and s[3] > 0]
        total = sum(w for _, _, w in points)
        if len(points) < 8 or total <= 0:
            return self.default_slope
        mx = sum(x * w for x, _, w in points) / total
        my = sum(y * w for _, y, w in points) / total
        sxx = sum(w * (x - mx) ** 2 for x, _, w in points)
        if sxx < 0.05 * total:  # comparables too similar in size to estimate a slope
            return self.default_slope
        slope = sum(w * (x - mx) * (y - my) for x, y, w in points) / sxx
        # Shrink towards the default with few points; clamp to a plausible range.
        shrink = len(points) / (len(points) + 10)
        slope = shrink * slope + (1 - shrink) * self.default_slope
        return max(self.SLOPE_BOUNDS[0], min(self.SLOPE_BOUNDS[1], slope))

    def value(self, lat, lon, segment, area, as_of, similar, similarity):
        """Return dict with estimate, or None when there are too few comparables.

        similar(item, strict) -> bool filters candidates; similarity(item) -> 0..1.
        """
        for ring_number, radius in enumerate(self.rings):
            strict = ring_number < len(self.rings) - 1
            candidates = []
            for d, item in self.index.within(lat, lon, radius):
                if item["segment"] != segment or item["date"] >= as_of or not similar(item, strict):
                    continue
                candidates.append((d, item))
            if len(candidates) >= self.min_comparables:
                break
        else:
            return None
        if len(candidates) < self.min_comparables:
            return None

        scored = []
        for d, item in candidates:
            factor = time_factor(self.price_index, segment, item["region"], item["date"], as_of)
            weight = (1.0 / (1.0 + d / 1000.0)) * _recency(item["date"], as_of) * max(similarity(item), 0.05)
            scored.append((weight, d, item, item["unit_price"] * factor, factor))
        scored.sort(key=lambda s: s[0], reverse=True)
        scored = scored[: self.max_comparables]

        # Size adjustment: unit prices fall with size. Fit the local elasticity
        # of unit price to area (weighted least squares on logs, clamped) and
        # move every comparable to the target's size before taking the median.
        slope = self._size_slope(scored)
        scored = [(w, d, item, unit * (area / item["area"]) ** slope, f) for w, d, item, unit, f in scored]

        unit = _weighted_median([(s[3], s[0]) for s in scored])
        values = sorted(s[3] for s in scored)
        q1, q3 = values[len(values) // 4], values[(3 * len(values)) // 4]
        dispersion = (q3 - q1) / unit if unit else 1.0
        median_distance = statistics.median(s[1] for s in scored)
        return {
            "unit_price": unit,
            "size_elasticity": round(slope, 3),
            "estimated_value": unit * area,
            "comparable_count": len(scored),
            "search_radius_m": radius,
            "median_distance_m": round(median_distance),
            "dispersion": dispersion,
            "comparables": [
                {"address": s[2]["address"], "date": s[2]["date"].isoformat(), "price": s[2]["price"],
                 "area": s[2]["area"], "unit_price": round(s[2]["unit_price"], 2),
                 "time_factor": round(s[4], 4), "distance_m": round(s[1]),
                 "lat": s[2]["lat"], "lon": s[2]["lon"]}
                for s in scored[:10]
            ],
        }


def confidence_for(result, range_by_level):
    """Confidence from evidence quality; ranges are calibrated by backtest (see VALUATION_MODEL.md)."""
    if result["comparable_count"] >= 10 and result["dispersion"] <= 0.6 and result["median_distance_m"] <= 3000:
        level = "high"
    elif result["comparable_count"] >= 7 and result["dispersion"] <= 1.0:
        level = "medium"
    else:
        level = "low"
    return level, range_by_level[level]


class HouseModel:
    # Median absolute error per confidence level in the 2026-12-05 backtest (docs/VALUATION_MODEL.md).
    RANGES = {"high": 0.21, "medium": 0.41, "low": 0.49}

    def __init__(self, sales):
        self.engine = ComparableValuer(sales, rings=(2000, 5000, 10000, 20000, 40000))

    def value(self, lat, lon, house_area, land_area, as_of, year=None, wear=None):
        """year / wear (%) come from the VZD building record of the target, when known."""
        def similar(item, strict):
            area_ok = 0.6 <= item["area"] / house_area <= 1.6 if strict else 0.45 <= item["area"] / house_area <= 2.2
            land_ok = True
            if land_area:
                ratio = item["land_area"] / land_area
                land_ok = 0.33 <= ratio <= 3.0 if strict else 0.2 <= ratio <= 5.0
            return area_ok and land_ok

        def similarity(item):
            score = 1.0 - min(abs(item["area"] - house_area) / house_area, 1.0)
            if land_area:
                score *= 1.0 - min(abs(math.log(item["land_area"] / land_area)) / 2.0, 0.8)
            if year and item.get("year"):
                score *= 1.0 - min(abs(item["year"] - year) / 60.0, 0.8)
            if wear is not None and item.get("wear") is not None:
                score *= 1.0 - min(abs(item["wear"] - wear) / 60.0, 0.8)
            return score

        result = self.engine.value(lat, lon, "house", house_area, as_of, similar, similarity)
        if result:
            result["confidence"], result["range_percent"] = confidence_for(result, self.RANGES)
        return result


class LandModel:
    RANGES = {"high": 0.27, "medium": 0.34, "low": 0.50}
    RINGS = {
        "building": (1500, 4000, 10000, 25000),
        "agricultural": (5000, 15000, 30000, 60000),
        "forest": (5000, 15000, 30000, 60000),
        "other": (3000, 10000, 25000, 50000),
    }

    def __init__(self, sales):
        self.engines = {
            group: ComparableValuer([s for s in sales if s["segment"] == group], rings=rings)
            for group, rings in self.RINGS.items()
        }

    def value(self, lat, lon, group, land_area, as_of):
        def similar(item, strict):
            ratio = item["area"] / land_area
            return 0.4 <= ratio <= 2.5 if strict else 0.2 <= ratio <= 5.0

        def similarity(item):
            return 1.0 - min(abs(math.log(item["area"] / land_area)) / 2.0, 0.9)

        result = self.engines[group].value(lat, lon, group, land_area, as_of, similar, similarity)
        if result:
            result["confidence"], result["range_percent"] = confidence_for(result, self.RANGES)
            if group == "forest":
                # Forest prices depend on timber stock, which the sales data does not describe.
                result["confidence"], result["range_percent"] = "low", self.RANGES["low"]
        return result
