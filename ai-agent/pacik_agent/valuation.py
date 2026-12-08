"""Market value from the existing PACIK.LV valuation API, plus commission maths.

The agent never computes its own value: it calls the same `/valuation` endpoint the
public site uses, so there is one model to maintain. Results are cached on the
property (valuation_json) and refreshed after VALUATION_MAX_AGE_DAYS.
"""
import json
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


class PacikValuationClient:
    # The public API allows /valuation 30/min and /search 120/min per IP; stay below.
    MIN_INTERVAL = {"/valuation": 2.5, "/search": 0.6}

    def __init__(self, base_url: str = PACIK_API, timeout: float = 90):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._last: dict[str, float] = {}
        self._cache: dict[tuple, str | None] = {}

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

    STREET_TYPES = ("iela", "gatve", "prospekts", "bulvāris", "aleja", "šoseja", "laukums")

    def street_variants(self, street: str) -> list[str]:
        """Portals drop the street type ('Valdemāra 39'); VZD has 'Krišjāņa Valdemāra iela 39'."""
        tokens = street.split()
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
                first = r["address"].split(",")[0].strip().casefold()
                if first == want or first.endswith(" " + want):
                    exact.append(r["address"])
            for candidate in exact:
                parts = [p.strip().casefold() for p in candidate.split(",")]
                if city_cf and city_cf in parts[1:]:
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
                "comparables": [
                    {k: c.get(k) for k in ("address", "date", "price", "area", "price_per_m2") if k in c}
                    for c in (body.get("comparables") or [])[:5]
                ],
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
