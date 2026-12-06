"""Weekly refresh of the VZD deal datasets from data.gov.lv (CC BY 4.0, "Valsts zemes dienests").

VZD republishes each dataset monthly under a new file name (the end date is in the name). For every
source this job:
1. reads the dataset's resources from the data.gov.lv CKAN API and picks the CSV by file-name prefix;
2. skips it when its URL and last_modified match the manifest;
3. streams the CSV into the bucket under `transactions/<YYYY-MM-DD>/<file>` (never over a live file);
4. validates the header (required columns) and the row count (at least 97% of the previous version);
5. only then points the manifest (`transactions/manifest.json`) at the new file.

The service reads the manifest at startup, so new instances use the new data; nothing is restarted.
A failed check leaves the manifest unchanged and logs an ERROR line.
"""
import json
import logging
import time
import urllib.request
from datetime import datetime, timezone

logger = logging.getLogger("pacik.data_refresh")

CKAN = "https://data.gov.lv/dati/api/3/action/package_show?id="
MANIFEST_BLOB = "transactions/manifest.json"
MIN_ROW_RATIO = 0.97
CHUNK = 1 << 20

# key -> (dataset, file-name prefix, required columns, blob used before the manifest existed)
SOURCES = {
    "apartment_deals": ("darijumi-ar-telpu-grupam", "tg_darijumi_",
                        {"DeaId", "ObjType", "Std", "DeaDate", "DeaAmount", "PregShareParts", "PregNrOfShares",
                         "FlatCount", "FlatTotalArea"},
                        "transactions/tg_darijumi_01012016-31102026.csv"),
    "apartment_coords": ("darijumi-ar-telpu-grupam", "tg_koordinatas_",
                         {"DeaId", "DdN", "DdE"}, "transactions/tg_koordinatas_01012016-31102026.csv"),
    "house_deals": ("darijumi-ar-zemes-vienibam-un-buvem", "zvb_darijumi_",
                    {"DeaId", "Std", "DeaDate", "DeaAmount", "BuiCadNr", "BuiUtCode", "BuiTotalArea",
                     "ParTotalArea", "ParCount"},
                    "transactions/zvb_darijumi_01012016-31102026.csv"),
    "house_coords": ("darijumi-ar-zemes-vienibam-un-buvem", "zvb_koordinatas_",
                     {"DeaId", "BuiCadNr", "DdN", "DdE"}, "transactions/zvb_koordinatas_01012016-31102026.csv"),
    "land_deals": ("darijumi-ar-zemes-vienibam", "zv_darijumi_",
                   {"DeaId", "Std", "DeaDate", "DeaAmount", "ParTotalArea", "PurCode"},
                   "transactions/zv_darijumi_01012016-31102016 (1).csv"),
    "land_coords": ("darijumi-ar-zemes-vienibam", "zv_vertibu_zonas_un_koordinatas_",
                    {"DeaId", "DdN", "DdE"}, "transactions/zv_vertibu_zonas_un_koordinatas_01012016-31102026.csv"),
}


def default_manifest():
    return {key: {"blob": legacy} for key, (_, _, _, legacy) in SOURCES.items()}


def load_manifest(bucket):
    blob = bucket.blob(MANIFEST_BLOB)
    manifest = default_manifest()
    try:
        if blob.exists():
            manifest.update(json.loads(blob.download_as_text()))
    except Exception:
        logger.exception("Data manifest unreadable; using the built-in file names")
    return manifest


def blob_name(manifest, key):
    return (manifest.get(key) or {}).get("blob") or SOURCES[key][3]


def _fetch_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "pacik-data-refresh/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def _open_url(url):
    request = urllib.request.Request(url, headers={"User-Agent": "pacik-data-refresh/1.0"})
    return urllib.request.urlopen(request, timeout=120)


def pick_resource(package, prefix):
    for resource in package.get("resources", []):
        filename = (resource.get("url") or "").rsplit("/", 1)[-1]
        if (resource.get("format") or "").upper() == "CSV" and filename.startswith(prefix):
            return resource, filename
    return None, None


def _copy_and_count(source, writer):
    """Stream source -> writer; return (header line, data rows, bytes)."""
    header, rows, size, first = None, 0, 0, b""
    while True:
        chunk = source.read(CHUNK)
        if not chunk:
            break
        writer.write(chunk)
        size += len(chunk)
        rows += chunk.count(b"\n")
        if header is None:
            first += chunk
            if b"\n" in first:
                header = first.split(b"\n", 1)[0]
    if header is None:
        header = first
    return header.decode("utf-8-sig", "replace").strip(), max(rows - 1, 0), size


def _columns(header):
    return {c.strip().strip('"') for c in header.split(",")}


def run(bucket, now=None, fetch_json=_fetch_json, open_url=_open_url, time_budget_s=700, dry_run=False):
    now = now or datetime.now(timezone.utc)
    started = time.monotonic()
    manifest = load_manifest(bucket)
    packages, report, changed = {}, {}, False

    for key, (dataset, prefix, required, _) in SOURCES.items():
        if time.monotonic() - started > time_budget_s:
            report[key] = "deferred (time budget)"
            continue
        try:
            if dataset not in packages:
                packages[dataset] = fetch_json(CKAN + dataset)["result"]
            resource, filename = pick_resource(packages[dataset], prefix)
            if resource is None:
                report[key] = "error: CSV resource not found"
                logger.error("Data refresh %s: CSV resource with prefix %s not found", key, prefix)
                continue
            current = manifest.get(key) or {}
            stamp = resource.get("last_modified") or resource.get("created") or ""
            if current.get("source_url") == resource["url"] and current.get("last_modified") == stamp:
                report[key] = "unchanged"
                continue
            if dry_run:
                report[key] = f"would update to {filename}"
                continue

            target = bucket.blob(f"transactions/{now:%Y-%m-%d}/{filename}")
            with open_url(resource["url"]) as source, target.open("wb") as writer:
                header, rows, size = _copy_and_count(source, writer)

            missing = required - _columns(header)
            previous_rows = current.get("rows")
            problem = None
            if missing:
                problem = f"missing columns {sorted(missing)}"
            elif previous_rows and rows < MIN_ROW_RATIO * previous_rows:
                problem = f"rows dropped from {previous_rows} to {rows}"
            elif rows < 1000:
                problem = f"only {rows} rows"
            if problem:
                target.delete()
                report[key] = "rejected: " + problem
                logger.error("Data refresh %s rejected (%s): %s", key, filename, problem)
                continue

            manifest[key] = {"blob": target.name, "source_url": resource["url"], "last_modified": stamp,
                             "rows": rows, "bytes": size, "updated": now.isoformat()}
            changed = True
            report[key] = f"updated: {filename}, {rows} rows"
            logger.info("Data refresh %s updated: %s (%s rows)", key, filename, rows)
        except Exception as error:
            report[key] = f"error: {type(error).__name__}"
            logger.exception("Data refresh %s failed", key)

    if changed:
        bucket.blob(MANIFEST_BLOB).upload_from_string(json.dumps(manifest, indent=1, ensure_ascii=False),
                                                      content_type="application/json")
    return {"changed": changed, "sources": report}
