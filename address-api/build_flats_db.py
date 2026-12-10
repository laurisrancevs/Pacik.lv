"""Build flats.db: flat (premise group) addresses per building, for the flat-number picker.

Inputs (VZD open data, data.gov.lv, CC BY 4.0):
- `aw_dziv.csv` from the address register dataset `varis-atvertie-dati` ("Telpu grupu adreses"):
  KODS (flat address code), VKUR_CD (building address code = `object_code` of /search),
  NOSAUKUMS (flat number), SORT_NOS (sort key), STATUSS (EKS = exists), DAT_BEIG (end date), STD.
- `premisegroup.zip` from the cadastre dataset (NĪVKIS XML), optional: adds register area, floor and
  premise count. Linked by PremiseGroupVARISCode = KODS. Streamed with iterparse; never loaded whole.

Output: SQLite with one row per existing flat address, indexed by building code. Upload it to
gs://pacik-lv-address-data/flats.db; the API reads it through the bucket mount.

    python build_flats_db.py --dziv aw_dziv.csv --premises premisegroup.zip --out flats.db
"""
import argparse
import csv
import os
import sqlite3
import sys
import time
import zipfile
from xml.etree import ElementTree as ET

NS = "{http://ivis.eps.gov.lv/XMLSchemas/100007/CadastreRegistry/v1-0}"
BUILDING_TYPE = "108"  # VKUR_TIPS of a building address
REQUIRED = {"KODS", "STATUSS", "VKUR_CD", "VKUR_TIPS", "NOSAUKUMS", "SORT_NOS", "DAT_BEIG", "STD"}

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE flats (code TEXT PRIMARY KEY, building TEXT NOT NULL, name TEXT NOT NULL, sort TEXT,
                    std TEXT, premise TEXT, area REAL, floor INTEGER, premises INTEGER);
"""


def _text(el, tag):
    node = el.find(NS + tag)
    return node.text.strip() if node is not None and node.text and node.text.strip() else None


def _num(value, cast=float):
    try:
        return cast(float(value)) if value not in (None, "") else None
    except ValueError:
        return None


def read_premises(zip_path):
    """{flat address code: (cadastre nr, area, floor, premise count)} from premisegroup.zip."""
    out = {}
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if not name.endswith(".xml"):
                continue
            with z.open(name) as stream:
                for _, el in ET.iterparse(stream, events=("end",)):
                    if el.tag != NS + "PremiseGroupBasicData":
                        continue
                    code = _text(el, "PremiseGroupVARISCode")
                    if code:
                        out[code] = (_text(el, "PremiseGroupCadastreNr"), _num(_text(el, "PremiseGroupArea")),
                                     _num(_text(el, "PremiseGroupBuildingFloor"), int),
                                     _num(_text(el, "PremiseGroupPremiseCount"), int))
                    el.clear()
    return out


def read_flats(csv_path):
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = REQUIRED - set(reader.fieldnames or [])
        if missing:
            raise SystemExit(f"aw_dziv.csv: missing columns {sorted(missing)}")
        for row in reader:
            if row["STATUSS"] != "EKS" or row["DAT_BEIG"].strip() or row["VKUR_TIPS"] != BUILDING_TYPE:
                continue
            code, building, name = row["KODS"].strip(), row["VKUR_CD"].strip(), row["NOSAUKUMS"].strip()
            if code and building and name:
                yield code, building, name, row["SORT_NOS"].strip(), row["STD"].strip()


def build(dziv, premises_zip, out):
    started = time.time()
    premises = read_premises(premises_zip) if premises_zip else {}
    tmp = out + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    rows = linked = 0
    batch = []
    for code, building, name, sort, std in read_flats(dziv):
        premise = premises.get(code, (None, None, None, None))
        linked += premise[0] is not None
        batch.append((code, building, name, sort, std) + premise)
        rows += 1
        if len(batch) >= 50_000:
            con.executemany("INSERT INTO flats VALUES (?,?,?,?,?,?,?,?,?)", batch)
            batch.clear()
    con.executemany("INSERT INTO flats VALUES (?,?,?,?,?,?,?,?,?)", batch)
    con.execute("CREATE INDEX ix_flats_building ON flats(building, sort)")
    con.executemany("INSERT INTO meta VALUES (?,?)", [
        ("built_at", time.strftime("%Y-%m-%dT%H:%M:%S")),
        ("source_dziv", os.path.basename(dziv)),
        ("source_premises", os.path.basename(premises_zip) if premises_zip else ""),
        ("flats", str(rows)),
        ("linked_to_cadastre", str(linked)),
    ])
    con.commit()
    con.execute("VACUUM")
    con.close()
    if rows < 100_000:
        os.remove(tmp)
        raise SystemExit(f"Only {rows} flats: the input looks wrong; nothing written")
    os.replace(tmp, out)
    print(f"{rows} flats, {linked} linked to cadastre ({linked / rows:.1%}), {time.time() - started:.0f} s -> {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dziv", required=True)
    parser.add_argument("--premises")
    parser.add_argument("--out", default="flats.db")
    args = parser.parse_args()
    build(args.dziv, args.premises, args.out)
    sys.exit(0)
