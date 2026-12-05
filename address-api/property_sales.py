"""Conservative comparable-sale model for detached houses and vacant land."""
import csv
import math
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import date
from statistics import median

COMMON = {
    "DeaId", "ObjType", "ArCity", "ArParish", "DeaDate", "DeaAmount", "ParCount",
    "ParShareParts", "ParNrOfShares", "ParTotalArea", "PurCode", "PurList",
}
HOUSE = {"BuiCadNr", "BuiShareParts", "BuiNrOfShares", "BuiUtCode", "BuiTotalArea"}
SNAPSHOT = re.compile(
    r"(zvb|zv)_(darijumi|koordinatas|vertibu_zonas_un_koordinatas)_\d{8}-(\d{8})\.csv",
    re.I,
)


APARTMENT_SNAPSHOT = re.compile(r"tg_darijumi_\d{8}-(\d{8})\.csv", re.I)


def apartment_snapshots(blobs):
    """Return VZD apartment sale snapshots in newest-first order."""
    releases = []
    for blob in blobs:
        match = APARTMENT_SNAPSHOT.fullmatch(blob.name.rsplit("/", 1)[-1])
        if not match:
            continue
        stamp = match[1]
        try:
            end = date(int(stamp[4:]), int(stamp[2:4]), int(stamp[:2]))
        except ValueError:
            continue
        releases.append((end, blob))
    return [blob for _, blob in sorted(releases, key=lambda release: release[0], reverse=True)]


def number(value):
    try:
        result = float(value.strip().replace(" ", "").replace(",", "."))
    except (AttributeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def key(value):
    return " ".join((value or "").casefold().split())


def sale_date(value):
    try:
        return date.fromisoformat(value)
    except ValueError:
        day, month, year = value.split(".")
        return date(int(year), int(month), int(day))


def whole(row, prefix):
    return row[prefix + "ShareParts"] == row[prefix + "NrOfShares"] == "1"


def eligible_row(kind, row):
    town = key(row["ArCity"] or row["ArParish"])
    price = number(row["DeaAmount"])
    plot = number(row["ParTotalArea"])
    if not (town and price and plot and row["ParCount"] == "1" and whole(row, "Par")):
        return None

    district = key(row.get("ArDistrict"))
    purpose = row["PurCode"].strip()
    if not re.fullmatch(r"\d{4}", purpose):
        return None
    # Mixed-use sales do not identify what portion of the price belongs to each use.
    purposes = set(re.findall(r"(?:^|[,; ])(\d{4})\s*\(", row["PurList"]))
    if purposes - {purpose}:
        return None
    if kind == "house":
        if row["ObjType"] not in {"ZE", "ZEIB"} or not whole(row, "Bui"):
            return None
        if row["BuiUtCode"] != "1110":
            return None
        area = number(row["BuiTotalArea"])
    else:
        if row["ObjType"] != "Z":
            return None
        area = plot
    if area is None:
        return None
    try:
        sold = sale_date(row["DeaDate"])
    except (ValueError, AttributeError):
        return None
    return (kind, row["DeaId"], town, district, purpose, sold.isoformat(), price, area, plot)


def load_coordinates(db, kind, stream):
    id_column = "BuiCadNr" if kind == "house" else "ParCadNr"
    reader = csv.DictReader(stream)
    if not {id_column, "DeaId", "DdN", "DdE"}.issubset(reader.fieldnames or []):
        raise ValueError(f"{kind} coordinate CSV has unexpected columns")
    db.execute("CREATE TEMP TABLE coordinates (deal TEXT, cadastre TEXT, lat REAL, lon REAL, "
               "PRIMARY KEY(deal, cadastre)) WITHOUT ROWID")

    def coordinates():
        for row in reader:
            lat, lon = number(row["DdN"]), number(row["DdE"])
            if lat and lon and 55 <= lat <= 59 and 20 <= lon <= 29:
                yield (row["DeaId"], row[id_column], lat, lon)

    db.executemany("INSERT OR REPLACE INTO coordinates VALUES (?, ?, ?, ?)", coordinates())


def load_sales(db, kind, stream, coordinate_stream=None):
    reader = csv.DictReader(stream)
    required = COMMON | (HOUSE if kind == "house" else set())
    missing = required - set(reader.fieldnames or [])
    if "ParCadNrList" not in set(reader.fieldnames or []):
        missing.add("ParCadNrList")
    if missing:
        raise ValueError(f"{kind} CSV missing columns: {', '.join(sorted(missing))}")

    if coordinate_stream is None:
        db.execute("CREATE TEMP TABLE coordinates (deal TEXT, cadastre TEXT, lat REAL, lon REAL)")
    else:
        load_coordinates(db, kind, coordinate_stream)

    # Count incompatible structures as additional rows in the sale.
    # Ordinary ancillary structures do not get a share of the sale price.
    db.execute("CREATE TEMP TABLE candidates (deal TEXT, eligible INTEGER, town TEXT, district TEXT, "
               "purpose TEXT, sold TEXT, price REAL, area REAL, plot REAL, cadastre TEXT)")
    def candidates():
        for row in reader:
            if not row["DeaId"]:
                continue
            if kind == "house" and row["BuiUtCode"] in {"1242", "1271", "1274"}:
                continue
            sale = eligible_row(kind, row)
            if sale is None:
                yield (row["DeaId"], 0, None, None, None, None, None, None, None, None)
            else:
                cadastre = row["BuiCadNr" if kind == "house" else "ParCadNrList"]
                yield (sale[1], 1, *sale[2:], cadastre)

    db.executemany("INSERT INTO candidates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", candidates())
    db.execute(
        "INSERT INTO sales SELECT ?, c.deal, c.town, c.district, c.purpose, c.sold, "
        "c.price, c.area, c.plot, g.lat, g.lon "
        "FROM (SELECT * FROM candidates GROUP BY deal HAVING count(*) = 1 AND min(eligible) = 1) c "
        "LEFT JOIN coordinates g ON g.deal = c.deal AND g.cadastre = c.cadastre",
        (kind,),
    )
    count = db.execute("SELECT count(*) FROM sales WHERE kind = ?", (kind,)).fetchone()[0]
    db.execute("DROP TABLE candidates")
    db.execute("DROP TABLE coordinates")
    if not count:
        raise ValueError(f"No eligible {kind} sales")
    return count


def build_index(path, sources, coordinate_sources=None):
    """Replace the index only after every supplied snapshot passes validation."""
    fd, staging = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    try:
        with closing(sqlite3.connect(staging)) as db, db:
            db.execute("PRAGMA temp_store=FILE")
            db.execute("""CREATE TABLE sales (
                kind TEXT, deal TEXT, town TEXT, district TEXT, purpose TEXT,
                sold TEXT, price REAL, area REAL, plot REAL, lat REAL, lon REAL, PRIMARY KEY (kind, deal)
            )""")
            counts = {}
            for kind, open_stream in sources.items():
                open_coordinates = (coordinate_sources or {}).get(kind)
                with open_stream() as stream:
                    if open_coordinates:
                        with open_coordinates() as coords:
                            counts[kind] = load_sales(db, kind, stream, coords)
                    else:
                        counts[kind] = load_sales(db, kind, stream)
            db.execute("CREATE INDEX sales_local ON sales(kind, town, district, purpose, sold)")
        os.replace(staging, path)
        return counts
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


def current_snapshots(blobs):
    selected = {}
    for blob in blobs:
        match = SNAPSHOT.fullmatch(blob.name.rsplit("/", 1)[-1])
        if not match:
            continue
        prefix, resource, stamp = (value.lower() for value in match.groups())
        try:
            end = date(int(stamp[4:]), int(stamp[2:4]), int(stamp[:2]))
        except ValueError:
            continue
        # VZD's October 2026 land CSV resource has a documented filename typo.
        if blob.name.rsplit("/", 1)[-1].lower() == "zv_darijumi_01012016-31102016.csv":
            end = date(2026, 10, 31)
        kind = "house" if prefix == "zvb" else "land"
        role = "sales" if resource == "darijumi" else "coordinates"
        selected.setdefault((kind, role), {})[end] = blob

    sales = {}
    coordinates = {}
    for kind in ("house", "land"):
        available = selected.get((kind, "sales"), {})
        if available:
            stamp = max(available)
            sales[kind] = available[stamp]
            match = selected.get((kind, "coordinates"), {}).get(stamp)
            if match:
                coordinates[kind] = match
    return sales, coordinates


def estimate(db, kind, town, district, area, plot, purpose, as_of, exclude=None, coordinates=None):
    """Compare recent, similar-sized properties within the same locality and use."""
    rows = db.execute(
        """SELECT sold, price, area, plot, lat, lon FROM sales
           WHERE kind = ? AND town = ? AND district = ? AND purpose = ?
             AND sold >= ? AND sold < ? AND area BETWEEN ? AND ?
             AND plot BETWEEN ? AND ? AND (? IS NULL OR deal <> ?)""",
        (kind, key(town), key(district), purpose,
         date.fromordinal(as_of.toordinal() - 3 * 365).isoformat(), as_of.isoformat(),
         area * 0.6, area / 0.6, plot * 0.5, plot * 2, exclude, exclude),
    ).fetchall()

    def distance(row):
        if coordinates is None or row[4] is None:
            return None
        lat, lon = coordinates
        return 111.2 * math.hypot(row[4] - lat, (row[5] - lon) * math.cos(math.radians(lat)))

    def similarity(row):
        sold, _, comparable_area, comparable_plot, _, _ = row
        separation = distance(row)
        return (abs(math.log(comparable_area / area))
                + abs(math.log(comparable_plot / plot))
                + (as_of - date.fromisoformat(sold)).days / 1095
                + (math.log1p(separation) if separation is not None else 0))

    if coordinates is not None:
        nearby = [row for row in rows if (distance(row) or 0) <= 8 and row[4] is not None]
        if len(nearby) >= 5:
            rows = nearby
        else:
            return None
    nearest = sorted(rows, key=similarity)[:15]
    if len(nearest) < 5:
        return None
    prices = sorted(price / comparable_area * area for _, price, comparable_area, _, _, _ in nearest)
    middle = median(prices)
    lower = min(median(prices[:len(prices) // 2]), middle * 0.85)
    upper = max(median(prices[(len(prices) + 1) // 2:]), middle * 1.15)
    return {
        "estimated_value": round(middle), "transaction_estimated_value": round(middle),
        "estimated_min": round(lower), "estimated_max": round(upper),
        "comparable_count": len(prices), "confidence": "low",
        "selection_method": "vzd_local_comparable_sales_v1",
    }
