"""Build buildings.db (one main building per VARIS address code) from VZD building.zip.

Several buildings on a parcel often share one address code (a house plus its sheds,
a kindergarten plus canopies). The main building is chosen as:
1. a residential building (use kind or name mentions "dzīvoj"), else any building;
2. among those, the largest total area.
The previous buildings.db kept whichever building came last, often a shed.

Streams the XML with iterparse; never loads a whole file into memory.

Usage:
    python build_buildings_db.py --zip building.zip --out buildings.db [--compare old_buildings.db]
"""
import argparse
import sqlite3
import zipfile
from xml.etree import ElementTree as ET

NS = "{http://ivis.eps.gov.lv/XMLSchemas/100007/CadastreRegistry/v1-0}"
COLUMNS = ("varis_code", "cadastre_nr", "building_name", "use_kind", "exploit_year",
           "floors", "material", "area", "depreciation")


def _text(element, path):
    found = element.find(path)
    return (found.text or "").strip() if found is not None and found.text else ""


def is_residential(building):
    return "dzīvoj" in f"{building['building_name']} {building['use_kind']}".casefold()


def _area(building):
    try:
        return float(building["area"].replace(",", "."))
    except ValueError:
        return 0.0


def rank(building):
    return (is_residential(building), _area(building))


def iter_buildings(zip_path):
    with zipfile.ZipFile(zip_path) as archive:
        for name in archive.namelist():
            if not name.endswith(".xml"):
                continue
            with archive.open(name) as stream:
                for _, element in ET.iterparse(stream, events=("end",)):
                    if element.tag != NS + "BuildingItemData":
                        continue
                    basic = element.find(NS + "BuildingBasicData")
                    if basic is not None:
                        yield {
                            "varis_code": _text(basic, NS + "VARISCode"),
                            "cadastre_nr": _text(basic, NS + "BuildingCadastreNr"),
                            "building_name": _text(basic, NS + "BuildingName"),
                            "use_kind": _text(basic, f"{NS}BuildingUseKind/{NS}BuildingUseKindName"),
                            "exploit_year": _text(basic, NS + "BuildingExploitYear"),
                            "floors": _text(basic, NS + "BuildingGroundFloors"),
                            # Kept empty as before: the apartment model takes material from sales.
                            "material": "",
                            "area": _text(basic, NS + "BuildingArea"),
                            "depreciation": _text(basic, NS + "BuildingDeprecation"),
                        }
                    element.clear()


def build(zip_path):
    best = {}
    seen = 0
    for building in iter_buildings(zip_path):
        seen += 1
        code = building["varis_code"]
        if code and (code not in best or rank(building) > rank(best[code])):
            best[code] = building
    return best, seen


def write(best, out_path):
    con = sqlite3.connect(out_path)
    try:
        con.execute("DROP TABLE IF EXISTS buildings")
        con.execute("""CREATE TABLE buildings (
    varis_code TEXT PRIMARY KEY,
    cadastre_nr TEXT,
    building_name TEXT,
    use_kind TEXT,
    exploit_year TEXT,
    floors TEXT,
    material TEXT,
    area TEXT,
    depreciation TEXT
)""")
        con.executemany(f"INSERT INTO buildings VALUES ({','.join('?' * len(COLUMNS))})",
                        ([b[c] for c in COLUMNS] for b in best.values()))
        con.commit()
    finally:
        con.close()


def compare(best, old_path):
    con = sqlite3.connect(old_path)
    con.row_factory = sqlite3.Row
    changed = became_residential = lost_residential = missing = 0
    for row in con.execute("SELECT * FROM buildings"):
        new = best.get(row["varis_code"])
        if new is None:
            missing += 1
            continue
        if new["cadastre_nr"] != row["cadastre_nr"]:
            changed += 1
            old_res, new_res = is_residential(dict(row)), is_residential(new)
            became_residential += new_res and not old_res
            lost_residential += old_res and not new_res
    con.close()
    return {"changed_building": changed, "became_residential": became_residential,
            "lost_residential": lost_residential, "codes_missing_in_new": missing}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--compare")
    args = parser.parse_args()
    best, seen = build(args.zip)
    print(f"buildings read: {seen}; address codes: {len(best)}; residential main: "
          f"{sum(is_residential(b) for b in best.values())}")
    write(best, args.out)
    if args.compare:
        print(compare(best, args.compare))


if __name__ == "__main__":
    main()
