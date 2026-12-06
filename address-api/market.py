"""Public market context for the result page: a map of comparable sales and a local price trend.

Privacy: map points never carry apartment numbers. Apartment points show the building address
(street and house number); house and land points show no address at all, only an approximate
position, the sale month, area and price per m².
"""
import re
import statistics
from datetime import date

from property_models import GeoIndex

_APARTMENT_SUFFIX = re.compile(r" - [^,]+(?=,)")
_POSTCODE = re.compile(r",\s*lv-?\d{4}\s*$", re.IGNORECASE)


def _unit(value):
    """Land in the countryside sells for well under 10 EUR/m²: keep cents there."""
    return round(value, 2) if value < 10 else round(value)


def building_address(address):
    """'Brīvības iela 95 - 23, Rīga, LV-1001' -> 'Brīvības iela 95, Rīga'."""
    text = _APARTMENT_SUFFIX.sub("", (address or "").strip(), count=1)
    return _POSTCODE.sub("", text).strip()


class AddressLocator:
    """Casefolded standard address (with or without postcode) -> (lat, lon)."""

    def __init__(self, rows, parse_float):
        self.full, self.short = {}, {}
        for row in rows:
            std = (row.get("STD", "") or "").casefold().strip()
            lat, lon = parse_float(row.get("DD_N")), parse_float(row.get("DD_E"))
            if std and lat and lon:
                self.full[std] = (lat, lon)
                self.short[_POSTCODE.sub("", std).strip()] = (lat, lon)

    def locate(self, address):
        text = _APARTMENT_SUFFIX.sub("", (address or "").casefold().strip(), count=1)
        return self.full.get(text) or self.short.get(_POSTCODE.sub("", text).strip())


def _as_date(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def apartment_sales_index(transactions, locator):
    """GeoIndex of apartment sales with a plausible price per m² (same bounds as the time index)."""
    items = []
    for row in transactions:
        day = _as_date(row.get("Darījuma datums_DTG"))
        try:
            price = float(str(row.get("Darījuma summa_DTG", "")).replace(" ", "").replace(",", "."))
            area = float(str(row.get("Dzīvokļa platība_DTG", "")).replace(" ", "").replace(",", "."))
        except ValueError:
            continue
        if day is None or price <= 0 or area <= 0 or not 300 <= price / area <= 10000:
            continue
        position = locator.locate(row.get("Adreses standartpieraksts_DTG"))
        if position:
            items.append({"lat": position[0], "lon": position[1], "date": day, "unit_price": price / area})
    return GeoIndex(items)


def local_trend(index, lat, lon, today, radii=(1000, 2000, 5000), years=8, min_per_year=5, min_years=4):
    """Median price per m² per calendar year around a point, using the smallest radius with enough data."""
    first_year = today.year - years + 1
    for radius in radii:
        by_year = {}
        for _, item in index.within(lat, lon, radius):
            day = _as_date(item["date"])
            if day and first_year <= day.year <= today.year:
                by_year.setdefault(day.year, []).append(item["unit_price"])
        points = [{"year": year, "median_price_per_m2": _unit(statistics.median(values)), "count": len(values)}
                  for year, values in sorted(by_year.items()) if len(values) >= min_per_year]
        if len(points) >= min_years:
            return {"radius_m": radius, "points": points}
    return None


def map_points(comparables, locate, show_address, limit=10):
    points = []
    for item in comparables[:limit]:
        position = item.get("lat") and item.get("lon") and (item["lat"], item["lon"]) or locate(item.get("address"))
        day = _as_date(item.get("date"))
        unit = item.get("price_per_m2_at_sale") or item.get("unit_price") or item.get("price_per_m2")
        if not position or not unit:
            continue
        points.append({
            "lat": round(position[0], 5),
            "lon": round(position[1], 5),
            "address": building_address(item.get("address")) if show_address else None,
            "month": day.strftime("%Y-%m") if day else None,
            "area": round(float(item["area"]), 1) if item.get("area") else None,
            "price_per_m2": _unit(float(unit)),
        })
    return points
