"""Build the agent's compact cadastre lookup DB from VZD open data (data.gov.lv, CC BY 4.0).

Inputs: the VZD "Kadastra informācijas sistēmas atvērtie dati" XML archives that PACIK
already keeps in gs://pacik-lv-address-data (building.zip, cadastre/parcel.zip,
cadastre/valuation.zip, cadastre/encumbrance.zip, cadastre/premisegroup.zip).
Output: one SQLite file with only the fields the agent shows (~10x smaller than the
generic cadastre.db), read by pacik_agent/cadastre.py.

Streaming XML parse (iterparse + clear): never loads an archive or a whole XML file.

    python build_cadastre_db.py <dir with the 5 zips> <out.db>
"""
import os
import sqlite3
import sys
import time
import zipfile
from xml.etree import ElementTree as ET

NS = "{http://ivis.eps.gov.lv/XMLSchemas/100007/CadastreRegistry/v1-0}"
SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE buildings (nr TEXT PRIMARY KEY, varis TEXT, parcel TEXT, name TEXT, use_kind TEXT, area REAL,
                        floors INTEGER, year INTEGER, walls TEXT, deprecation TEXT, flats INTEGER);
CREATE TABLE parcels (nr TEXT PRIMARY KEY, area REAL, purpose TEXT, status TEXT);
CREATE TABLE premises (nr TEXT PRIMARY KEY, building TEXT, varis TEXT, name TEXT, floor INTEGER,
                       rooms INTEGER, area REAL);
CREATE TABLE cad_values (nr TEXT, kind TEXT, value INTEGER, date TEXT);
CREATE TABLE encumbrances (nr TEXT, code TEXT, name TEXT, area REAL, unit TEXT, since TEXT);
"""
INDEXES = """
CREATE INDEX ix_b_varis ON buildings(varis);
CREATE INDEX ix_b_parcel ON buildings(parcel);
CREATE INDEX ix_p_building ON premises(building);
CREATE INDEX ix_v_nr ON cad_values(nr);
CREATE INDEX ix_e_nr ON encumbrances(nr);
"""


def _ns(path):
    return "/".join(NS + p for p in path.split("/"))


def _t(el, path):
    node = el.find(_ns(path))
    return node.text.strip() if node is not None and node.text and node.text.strip() else None


def _num(value, cast=float):
    try:
        return cast(float(value)) if value not in (None, "") else None
    except ValueError:
        return None


def _items(zip_path, item_tag):
    """Yield every <item_tag> element of every XML in the archive, one at a time."""
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if not name.endswith(".xml"):
                continue
            with z.open(name) as fh:
                for event, el in ET.iterparse(fh, events=("end",)):
                    if el.tag == NS + item_tag:
                        yield el
                        el.clear()


def buildings(zip_path):
    for el in _items(zip_path, "BuildingItemData"):
        b = el.find(_ns("BuildingBasicData"))
        if b is None:
            continue
        walls = None
        for c in el.iter(NS + "ConstructionDataList"):
            if (_t(c, "BuildingElementName") or "").startswith("Sienas"):
                walls = _t(c, "BuildingElementMaterialKindList/BuildingElementMaterialKind/MaterialKindName")
                break
        parcel = None
        for rel in el.findall(_ns("ObjectRelation")):
            if _t(rel, "ObjectType") == "PARCEL":
                parcel = _t(rel, "ObjectCadastreNr")
        nr = _t(b, "BuildingCadastreNr")
        yield (nr, _t(b, "VARISCode"), parcel or (nr[:11] if nr else None), _t(b, "BuildingName"),
               _t(b, "BuildingUseKind/BuildingUseKindName"), _num(_t(b, "BuildingArea")),
               _num(_t(b, "BuildingGroundFloors"), int), _num(_t(b, "BuildingExploitYear"), int), walls,
               _t(b, "BuildingDeprecation"), _num(_t(b, "BuildingPregCount"), int))


def parcels(zip_path):
    for el in _items(zip_path, "ParcelItemData"):
        b = el.find(_ns("ParcelBasicData"))
        purposes = [f"{_t(p, 'LandPurposeKind/LandPurposeKindName')} ({_t(p, 'LandPurposeArea')} m²)"
                    for p in el.iter(NS + "LandPurposeData")]
        yield (_t(b, "ParcelCadastreNr"), _num(_t(b, "ParcelArea")), "; ".join(purposes)[:500],
               _t(b, "ParcelStatus/ParcelStatusKindName"))


def premises(zip_path):
    for el in _items(zip_path, "PremiseGroupItemData"):
        b = el.find(_ns("PremiseGroupBasicData"))
        building = _t(el, "ObjectRelation/ObjectCadastreNr")
        yield (_t(b, "PremiseGroupCadastreNr"), building, _t(b, "PremiseGroupVARISCode"), _t(b, "PremiseGroupName"),
               _num(_t(b, "PremiseGroupBuildingFloor"), int), _num(_t(b, "PremiseGroupPremiseCount"), int),
               _num(_t(b, "PremiseGroupArea")))


def values(zip_path):
    for el in _items(zip_path, "ValuationItemData"):
        nr = _t(el, "ObjectRelation/ObjectCadastreNr")
        for row in el.iter(NS + "ValuationRowData"):
            if _t(row, "ValueType") == "prog":  # next year's fiscal forecast: not shown, 1/3 of the rows
                continue
            yield (nr, _t(row, "ValueType"), _num(_t(row, "ObjectCadastralValue"), int),
                   _t(row, "ObjectCadastralValueDate"))


def encumbrances(zip_path):
    for el in _items(zip_path, "EncumbranceItemData"):
        nr = _t(el, "ObjectRelation/ObjectCadastreNr")
        for row in el.iter(NS + "EncumbranceRowData"):
            yield (nr, _t(row, "EncumbranceKind/EncumbranceKindId"), _t(row, "EncumbranceKind/EncumbranceKindName"),
                   _num(_t(row, "EncumbranceArea")), _t(row, "EncumbranceMeasure"),
                   _t(row, "EncumbranceEstablishDate"))


JOBS = [  # (table, zip, generator, placeholders)
    ("buildings", "building.zip", buildings, 11),
    ("parcels", "parcel.zip", parcels, 4),
    ("premises", "premisegroup.zip", premises, 7),
    ("cad_values", "valuation.zip", values, 4),
    ("encumbrances", "encumbrance.zip", encumbrances, 6),
]


def build(src_dir: str, out: str) -> dict:
    if os.path.exists(out):
        os.remove(out)
    con = sqlite3.connect(out)
    con.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + SCHEMA)
    counts = {}
    for table, zip_name, gen, n in JOBS:
        started, batch, total = time.time(), [], 0
        sql = f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' * n)})"
        for row in gen(os.path.join(src_dir, zip_name)):
            if not row[0]:
                continue
            batch.append(row)
            if len(batch) >= 20000:
                con.executemany(sql, batch)
                total += len(batch)
                batch = []
        con.executemany(sql, batch)
        total += len(batch)
        con.commit()
        counts[table] = total
        print(f"{table}: {total} rows in {time.time() - started:.0f} s", flush=True)
    con.executescript(INDEXES)
    con.executemany("INSERT INTO meta VALUES (?,?)", [
        ("built_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        ("source", "VZD Kadastra informācijas sistēmas atvērtie dati (data.gov.lv, CC BY 4.0)"),
        *[(f"rows_{k}", str(v)) for k, v in counts.items()]])
    con.commit()
    con.execute("VACUUM")
    con.close()
    return counts


if __name__ == "__main__":
    print(build(sys.argv[1], sys.argv[2]))
