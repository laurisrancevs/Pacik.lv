"""Market value from the existing PACIK.LV valuation API, plus commission maths.

The agent never computes its own value: it calls the same `/valuation` endpoint the
public site uses, so there is one model to maintain. Results are cached on the
property (valuation_json) and refreshed after VALUATION_MAX_AGE_DAYS.
"""
import json
import re
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from .store import Store

logger = logging.getLogger("pacik_agent.valuation")

PACIK_API = os.environ.get("PACIK_API_URL", "https://pacik-address-api-581028202745.europe-west1.run.app")
VALUATION_MAX_AGE_DAYS = 30
API_TYPE = {"apartment": "Dzīvoklis", "house": "Privātmāja", "land": "Zeme"}


ABBREVIATIONS = {"pr.": "prospekts", "prosp.": "prospekts", "gt.": "gatve", "bulv.": "bulvāris", "š.": "šoseja",
                 "šos.": "šoseja", "al.": "aleja", "lauk.": "laukums", "nab.": "krastmala", "d.": "dambis"}


KORPUSS = re.compile(r"(\d+[A-Za-z]?)\s*k\.?\s*-?\s*(\d+)\b", re.I)


class PacikValuationClient:
    # The public API allows /valuation 30/min and /search 120/min per IP; stay below.
    MIN_INTERVAL = {"/valuation": 2.5, "/search": 0.6}

    def __init__(self, base_url: str = PACIK_API, timeout: float = 90):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._last: dict[str, float] = {}
        self._cache: dict[tuple, str | None] = {}
        self._codes: dict[str, str] = {}  # VZD address -> address code (VARIS), for the cadastre profile

    def _throttle(self, path: str):
        wait = self.MIN_INTERVAL.get(path, 0) - (time.monotonic() - self._last.get(path, 0))
        if wait > 0:
            time.sleep(wait)
        self._last[path] = time.monotonic()

    def _get(self, path: str, params: dict) -> tuple[int, dict]:
        self._throttle(path)
        url = f"{self.base_url}{path}?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as err:
            try:
                return err.code, json.load(err)
            except ValueError:
                return err.code, {}

    STREET_TYPES = ("iela", "gatve", "prospekts", "bulvāris", "aleja", "šoseja", "laukums", "dambis", "krastmala")

    def street_variants(self, street: str) -> list[str]:
        """Portals drop the street type ('Valdemāra 39'); VZD has 'Krišjāņa Valdemāra iela 39'."""
        street = KORPUSS.sub(r"\1 k-\2", street)  # '162k2', '285 k. 5' -> VZD '162 k-2'
        tokens = [ABBREVIATIONS.get(t.casefold(), t) for t in street.split()]  # 'pr.' -> 'prospekts'
        street = " ".join(tokens)
        if KORPUSS.search(street) or " k-" in street:
            tokens = street.split()
            tokens = tokens[:-2] + [" ".join(tokens[-2:])]  # keep '162 k-2' as one house number
        if len(tokens) < 2 or any(t.casefold() in self.STREET_TYPES for t in tokens[:-1]):
            return [street]
        name, number = " ".join(tokens[:-1]), tokens[-1]
        return [street] + [f"{name} {kind} {number}" for kind in self.STREET_TYPES[:4]]

    def resolve_address(self, address: str, city: str) -> str | None:
        """Map a portal address to the VZD standard form the valuation needs."""
        street = address.split(",")[0].strip()
        city_cf = (city or "").strip().casefold()
        key = (street.casefold(), city_cf)
        if key in self._cache:
            return self._cache[key]
        result = None
        for variant in self.street_variants(street):
            result = self._search(variant, city, city_cf)
            if result:
                break
        self._cache[key] = result
        return result

    def address_code(self, address: str, city: str) -> str | None:
        """VZD address code (VARIS) of a portal address, for the cadastre profile."""
        resolved = address if "LV-" in (address or "") else self.resolve_address(address or "", city)
        if resolved and resolved not in self._codes:
            street, town = split_address(resolved)
            self._search(street, town, town.casefold())
        return self._codes.get(resolved) if resolved else None

    def _search(self, street: str, city: str, city_cf: str) -> str | None:
        # /search is a substring match capped at 10 results, so put the town in the query.
        queries = [f"{street}, {city}".strip(", "), street] if city_cf else [street]
        want = street.casefold()
        for query in queries:
            status, body = self._get("/search", {"q": query})
            if status != 200:
                continue
            exact = []
            for r in body.get("results", []):
                if r.get("object_code"):
                    self._codes[r["address"]] = str(r["object_code"])
                first = r["address"].split(",")[0].strip().casefold()
                if first == want or first.endswith(" " + want):
                    exact.append(r["address"])
            for candidate in exact:
                parts = [p.strip().casefold() for p in candidate.split(",")]
                # "Mārupe" in the advert, "Tīraine, Mārupes pag., Mārupes nov." in VZD
                if city_cf and any(p == city_cf or p.startswith(city_cf) for p in parts[1:]):
                    return candidate
            if len(exact) == 1 and not city_cf:
                return exact[0]
        return None

    def value(self, prop: dict) -> dict:
        """Returns {"status": ok|insufficient_data|address_not_found|error, ...}."""
        kind = prop["property_type"]
        area = prop["land_area"] if kind == "land" else prop["area"]
        if not area:
            return {"status": "insufficient_data", "message": "Nav zināma platība."}
        address = prop["address"]
        if "LV-" not in address:
            address = self.resolve_address(prop["address"], prop["city"]) or address
        street, city = split_address(address)
        params = {"q": street, "area": area, "city": prop["city"] or city, "property_type": API_TYPE[kind]}
        if kind == "house" and prop["land_area"]:
            params["land_area"] = prop["land_area"]
        if kind == "land" and prop["land_type"]:
            params["land_type"] = prop["land_type"]
        status, body = self._get("/valuation", params)
        if status == 200 and body.get("estimated_value"):
            comps = [{k: c.get(k) for k in ("address", "date", "price", "area", "price_per_m2", "selection_tier",
                                             "rooms", "floor", "building_year") if c.get(k) is not None}
                     for c in (body.get("comparables") or [])[:12]]
            for c, raw in zip(comps, body.get("comparables") or []):
                if "price_per_m2" not in c and raw.get("unit_price"):  # houses/land: unit price x time factor
                    c["price_per_m2"] = round(float(raw["unit_price"]) * float(raw.get("time_factor") or 1), 2)
                if raw.get("distance_m") is not None:
                    c["distance_m"] = raw["distance_m"]
            target = body.get("target_building") or {}
            return {
                "status": "ok",
                "estimated_value": body["estimated_value"],
                "estimated_min": body.get("estimated_min"),
                "estimated_max": body.get("estimated_max"),
                "price_per_m2": round(body["estimated_value"] / area) if area else None,
                "comparable_count": body.get("comparable_count"),
                "confidence": body.get("confidence_label") or body.get("confidence"),
                "model": body.get("selection_method") or body.get("model"),
                "resolved_address": address,
                "comparables": comps,
                "levels": value_levels(body["estimated_value"], area, comps, body.get("estimated_min"),
                                       body.get("estimated_max"), kind),
                "same_building_deals": body.get("building_comparable_count"),
                "address_code": str(body.get("target_varis_code") or self._codes.get(address) or "") or None,
                "building": {k: target.get(k) for k in ("cadastre_nr", "exploit_year", "floors", "area", "use_kind")
                             if target.get(k)} or None,
            }
        detail = body.get("detail") if isinstance(body, dict) else None
        code = detail.get("code") if isinstance(detail, dict) else None
        message = detail.get("message") if isinstance(detail, dict) else (detail or "")
        if code == "insufficient_comparables":
            return {"status": "insufficient_data", "message": message}
        if code == "address_not_found":
            return {"status": "address_not_found", "message": message}
        if 400 <= status < 500 and status != 429 and message:
            # The model declined (e.g. the building is not residential): final, not retried.
            return {"status": "not_valued", "message": str(message)[:300]}
        return {"status": "error", "message": f"HTTP {status}: {message}"[:300]}


def value_levels(estimate: float, area, comps: list[dict], model_min=None, model_max=None,
                 kind: str = "apartment") -> dict:
    """Conservative / most likely / optimistic value (owner's spec of 2026-12-08, point 4).

    Most likely = the PACIK model's estimate. With >= 5 comparable deals the other two are
    the 25th and 75th percentile of their (time-adjusted) EUR/m² times the area, kept on the
    right side of the estimate; with fewer deals the model's own min/max are used and the
    basis says so. Deal prices only: listing prices and cadastral values never enter here.
    """
    ppm = sorted(float(c["price_per_m2"]) for c in comps if c.get("price_per_m2"))
    if kind != "apartment":  # house/land €/m² mixes land and building: quartiles would mislead
        return {"conservative": model_min, "likely": estimate, "optimistic": model_max,
                "basis": f"modeļa diapazons, {len(ppm)} darījumi tuvumā"}
    if area and len(ppm) >= 5:
        def q(f):
            i = (len(ppm) - 1) * f
            lo, hi = int(i), min(int(i) + 1, len(ppm) - 1)
            return ppm[lo] + (ppm[hi] - ppm[lo]) * (i - lo)
        low, high = round(q(0.25) * float(area), -2), round(q(0.75) * float(area), -2)
        if model_min:
            low = max(low, model_min)   # never wider than the model's own range
        if model_max:
            high = min(high, model_max)
        return {"conservative": min(low, estimate), "likely": estimate, "optimistic": max(high, estimate),
                "basis": f"{len(ppm)} darījumu €/m² 25.–75. procentile"}
    return {"conservative": model_min, "likely": estimate, "optimistic": model_max,
            "basis": f"modeļa diapazons ({len(ppm)} darījumi — mazāk par 5)"}


def split_address(address: str) -> tuple[str, str]:
    """'Brīvības iela 100, Rīga, LV-1050' -> ('Brīvības iela 100', 'Rīga') (as the public site does)."""
    parts = [part.strip() for part in (address or "").split(",") if part.strip()]
    if parts and parts[-1].upper().startswith("LV-"):
        parts.pop()
    return (parts[0] if parts else (address or "").strip()), (parts[1] if len(parts) > 1 else "Rīga")


def valuation_inputs(prop: dict) -> str:
    return "|".join(str(prop.get(k) or "") for k in ("property_type", "address", "city", "area", "land_area",
                                                      "land_type"))


def ensure_valuation(store: Store, property_id: int, client, force: bool = False) -> dict | None:
    prop = store.one("SELECT * FROM properties WHERE id=?", (property_id,))
    if prop is None:
        return None
    inputs = valuation_inputs(prop)
    cached = json.loads(prop["valuation_json"]) if prop["valuation_json"] else None
    # Results stored before inputs were recorded count as current only when they succeeded.
    same_inputs = cached is not None and (cached.get("inputs") == inputs or (
        "inputs" not in cached and prop["valuation_status"] == "ok"))
    if prop["valuation_at"] and not force and same_inputs:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(prop["valuation_at"])
        if age < timedelta(days=VALUATION_MAX_AGE_DAYS) and prop["valuation_status"] != "error":
            return cached
    try:
        result = client.value(prop)
    except Exception as err:  # network errors must not stop an import
        logger.warning("valuation failed for property %s: %s", property_id, err)
        result = {"status": "error", "message": str(err)[:300]}
    result["inputs"] = inputs  # a later change in area/land type/address triggers a new valuation
    with store.tx() as conn:
        conn.execute("UPDATE properties SET valuation_json=?, valuation_status=?, valuation_at=? WHERE id=?",
                     (json.dumps(result, ensure_ascii=False), result["status"],
                      datetime.now(timezone.utc).isoformat(), property_id))
    return result


def commission(price: float | None, rate: float, minimum: float = 0.0) -> float | None:
    """Agent's gross commission for selling at `price` (EUR), not below `minimum`."""
    if not price or rate <= 0:
        return None
    return round(max(price * rate, minimum))
