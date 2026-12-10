"""Flat numbers per building from flats.db (built by build_flats_db.py from VZD open data).

The file is read through the read-only bucket mount; when it is missing the site simply shows a
free-text flat number field. Nothing here may break address search or valuation.
"""
import logging
import os
import sqlite3
import threading

logger = logging.getLogger(__name__)
DB_PATH = os.environ.get("PACIK_FLATS_DB", "/mnt/pacik-data/flats.db")
MAX_FLATS = 2000
_local = threading.local()


def available(path: str | None = None) -> bool:
    return os.path.exists(path or DB_PATH)


def _con(path: str | None = None):
    path = path or DB_PATH
    cache = getattr(_local, "cons", None)
    if cache is None:
        cache = _local.cons = {}
    if path not in cache:
        con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True, check_same_thread=False)
        con.row_factory = sqlite3.Row
        cache[path] = con
    return cache[path]


def _valid_code(code) -> bool:
    return isinstance(code, str) and code.isdigit() and 6 <= len(code) <= 12


def flats_in_building(building_code: str, path: str | None = None) -> list[dict] | None:
    """Flats of one building, in register order; None when the data file is unavailable."""
    if not _valid_code(building_code):
        return []
    if not available(path):
        return None
    rows = _con(path).execute(
        "SELECT code, name, std, area, floor, premises FROM flats WHERE building=? ORDER BY sort LIMIT ?",
        (building_code, MAX_FLATS)).fetchall()
    return [{"code": r["code"], "number": r["name"], "address": r["std"], "area": r["area"], "floor": r["floor"],
             "premises": r["premises"]} for r in rows]


def suggestions(building: dict, typed: str, limit: int = 10, path: str | None = None) -> list[dict]:
    """Flat suggestions in one building for the address box: exact number first, then numbers starting
    with what was typed, in register order. `building` is a /search result."""
    items = flats_in_building(building.get("object_code") or "", path) or []
    typed = (typed or "").casefold()
    exact = [f for f in items if f["number"].casefold() == typed]
    starts = [f for f in items if f["number"].casefold().startswith(typed) and f not in exact]
    return [{"address": f["address"] or f"{building['address']} - {f['number']}", "object_code": building["object_code"],
             "building_address": building["address"], "flat_code": f["code"], "flat_number": f["number"],
             "area": f["area"], "floor": f["floor"]} for f in (exact + starts)[:limit]]


def flat(flat_code: str, path: str | None = None) -> dict | None:
    """One flat by its address code: building, number, cadastre premise group nr, area, floor."""
    if not _valid_code(flat_code) or not available(path):
        return None
    r = _con(path).execute("SELECT * FROM flats WHERE code=?", (flat_code,)).fetchone()
    return dict(r) if r is not None else None
