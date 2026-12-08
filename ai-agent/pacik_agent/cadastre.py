"""Property profile from VZD cadastre open data (owner's spec of 2026-12-08, point 2).

Source: VZD "Kadastra informācijas sistēmas atvērtie dati" (data.gov.lv, CC BY 4.0), packed
by tools/build_cadastre_db.py into a compact SQLite file. kadastrakarte.lv and tirgusdati.lv
forbid automated collection without written permission, so the agent reads the same public
registers at their source and only *links* to those sites for a manual look.

Chain: advert address -> VZD address code (PACIK /search or /valuation) -> building
(BuildingVARISCode) -> parcel (cadastre number of the building's land) -> cadastral values
and encumbrances. A flat is matched to its premise group only when exactly one group in
the building has the advert's floor and area (±1.5 m²); otherwise only the building is shown.
Nothing is guessed: no match means no cadastre data, never data of a neighbouring property.
"""
import logging
import os
import sqlite3
import threading
import urllib.parse

logger = logging.getLogger(__name__)
DB_PATH = os.environ.get("AGENT_CADASTRE_DB", "/mnt/pacik-data/cadastre/agent_cadastre.db")
SOURCE = "VZD kadastra atvērtie dati"
VERSION = "2026-12-08.3"  # bump when linking improves: "no match" profiles are retried once
VALUE_KIND = {"univ": "universālā kadastrālā vērtība", "fisc": "fiskālā kadastrālā vērtība",
              "prog": "prognozētā fiskālā vērtība"}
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


def _values(con, nr: str) -> dict:
    out = {}
    for r in con.execute("SELECT kind, value, date FROM cad_values WHERE nr=?", (nr,)):
        out[r["kind"]] = {"value": r["value"], "date": r["date"]}
    return out


def _encumbrances(con, parcel: str) -> list[dict]:
    seen, out = set(), []
    # The parcel and its parts (parcel nr + 3 digits); a range keeps the index in use (LIKE would scan).
    for r in con.execute("SELECT code, name, area, unit FROM encumbrances WHERE nr>=? AND nr<?",
                         (parcel, parcel + ":")):
        key = r["code"]
        if key in seen:
            continue
        seen.add(key)
        out.append({"code": r["code"], "name": r["name"], "area": r["area"], "unit": r["unit"]})
    return out


# Routine utility protection zones (cables, pipes, 0.4–20 kV lines) are everywhere in towns: not risks.
RISK_ANY = ("kultūras pieminek", "unesco", "applūst", "plūdu")
RISK_LAND = ("servitūt", "virszemes ūdensobjekt", "krasta kāp", "110 kilovolt", "330 kilovolt", "augstspiediena",
             "dzelzceļ", "liegum", "aerodrom", "lidlauk", "meža aizsargjosl", "piesārņot")


def _pick_building(con, address_code: str, property_type: str):
    rows = con.execute("SELECT * FROM buildings WHERE varis=?", (str(address_code),)).fetchall()
    if not rows:
        return None
    living = [r for r in rows if "dzīvoj" in f"{r['name'] or ''} {r['use_kind'] or ''}".casefold()
              or "dzīvok" in (r["use_kind"] or "").casefold()]
    pool = living or rows
    return max(pool, key=lambda r: r["area"] or 0)


def _pick_flat(con, building_nr: str, area, floor):
    if not area:
        return None, 0
    rows = con.execute("SELECT * FROM premises WHERE building=? AND area BETWEEN ? AND ?",
                       (building_nr, float(area) - 1.5, float(area) + 1.5)).fetchall()
    if floor is not None:
        rows = [r for r in rows if r["floor"] in (None, int(floor))] or []
    return (rows[0], 1) if len(rows) == 1 else (None, len(rows))


def profile(address_code: str | None, property_type: str, area=None, land_area=None, floor=None, rooms=None,
            year_in_text: int | None = None, path: str | None = None) -> dict:
    """{'status': ok|no_match|unavailable, ...}: building, parcel, values, encumbrances, mismatches."""
    if not address_code:
        return {"status": "no_match", "message": "Adrese nav piesaistīta VZD adrešu reģistram."}
    if not available(path):
        return {"status": "unavailable", "message": "Kadastra datu fails nav pieejams."}
    con = _con(path)
    meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
    building = _pick_building(con, address_code, property_type)
    if building is None and property_type != "land":
        return {"status": "no_match", "message": "VZD kadastrā nav ēkas ar šo adreses kodu.",
                "address_code": address_code}
    out: dict = {"status": "ok", "source": SOURCE, "data_built": meta.get("built_at"), "address_code": address_code,
                 "match": "building", "mismatches": [], "risks": []}
    parcel_nr = None
    if building is not None:
        out["building"] = {k: building[k] for k in ("nr", "name", "use_kind", "area", "floors", "year", "walls",
                                                    "deprecation", "flats")}
        parcel_nr = building["parcel"]
        out["building"]["values"] = _values(con, building["nr"])
    if property_type == "apartment" and building is not None:
        flat, candidates = _pick_flat(con, building["nr"], area, floor)
        if flat is not None:
            out["match"] = "flat"
            out["flat"] = {k: flat[k] for k in ("nr", "name", "floor", "rooms", "area")}
            out["flat"]["values"] = _values(con, flat["nr"])
        else:
            out["flat_candidates"] = candidates
    if parcel_nr:
        parcel = con.execute("SELECT * FROM parcels WHERE nr=?", (parcel_nr,)).fetchone()
        if parcel is not None:
            out["parcel"] = {"nr": parcel["nr"], "area": parcel["area"], "purpose": parcel["purpose"],
                             "status": parcel["status"], "values": _values(con, parcel["nr"])}
        enc = _encumbrances(con, parcel_nr)
        out["encumbrances"] = enc
        words = RISK_ANY + (RISK_LAND if property_type in ("house", "land") else ())
        out["risks"] = [e["name"] for e in enc if any(w in (e["name"] or "").casefold() for w in words)]
    # Advert vs register (houses and land matter most: land area, house area, year).
    b, p = out.get("building"), out.get("parcel")
    if property_type == "house" and b and area and b["area"] and abs(float(area) - b["area"]) / b["area"] > 0.15:
        out["mismatches"].append(f"Sludinājumā mājas platība {area:g} m², kadastrā {b['area']:g} m²")
    if property_type in ("house", "land") and p and land_area and p["area"] and \
            abs(float(land_area) - p["area"]) / p["area"] > 0.10:
        out["mismatches"].append(f"Sludinājumā zemes platība {land_area:g} m², kadastrā {p['area']:g} m²")
    if property_type == "house" and b and (b.get("flats") or 0) >= 2 and out["mismatches"]:
        out["mismatches"].append(f"Kadastrā ēkā {b['flats']} dzīvokļi (dvīņu/rindu māja?) — "
                                 "sludinājums var būt par daļu no ēkas un zemes")
    if year_in_text and b and b["year"] and abs(int(year_in_text) - int(b["year"])) > 2:
        out["mismatches"].append(f"Sludinājumā būvniecības gads {year_in_text}, kadastrā {b['year']}")
    out["cadastral_value"] = total_value(out, property_type)
    return out


def total_value(p: dict, property_type: str = "house") -> dict | None:
    """Universal cadastral value of what is sold: flat; or building + parcel (house); or parcel (land).

    A flat that could not be identified gets none (the building's value is not the flat's)."""
    def pick(obj):
        vals = (obj or {}).get("values") or {}
        return vals.get("univ") or vals.get("fisc")
    if p.get("flat"):
        v = pick(p["flat"])
        return v and {"value": v["value"], "date": v["date"], "of": "dzīvoklis"}
    if property_type == "apartment":
        return None
    parts = [pick(p.get("building")), pick(p.get("parcel"))]
    parts = [x for x in parts if x]
    if not parts:
        return None
    return {"value": sum(x["value"] for x in parts), "date": parts[0]["date"],
            "of": "ēka un zeme" if len(parts) == 2 else "daļēji"}


def links(url: str | None, cadastre_nr: str | None, address: str | None) -> dict:
    """Pages for the agent to open by hand (manual use is allowed by both sites' terms)."""
    out = {}
    if url and "ss.com" in url:
        out["tirgusdati"] = "https://tirgusdati.lv/vesture?" + urllib.parse.urlencode({"q": url})
    if cadastre_nr:
        out["kadastrakarte"] = "https://kadastrakarte.lv/ipasumu-karte.html?" + urllib.parse.urlencode(
            {"q": cadastre_nr})
    elif address:
        out["kadastrakarte"] = "https://kadastrakarte.lv/meklet?" + urllib.parse.urlencode(
            {"mode": "props", "q": address})
    return out
