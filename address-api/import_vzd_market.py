"""Copy official VZD CSV releases to immutable, versioned GCS object names."""
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen

from google.cloud import storage

from property_sales import APARTMENT_SNAPSHOT, SNAPSHOT

DATASETS = (
    "darijumi-ar-zemes-vienibam-un-buvem",
    "darijumi-ar-zemes-vienibam",
    "darijumi-ar-telpu-grupam",
)


def csv_resources(dataset):
    endpoint = f"https://data.gov.lv/dati/api/3/action/package_show?id={dataset}"
    with urlopen(endpoint, timeout=30) as response:
        payload = json.load(response)
    if not payload.get("success"):
        raise ValueError(f"VZD catalogue unavailable for {dataset}")
    urls = []
    for resource in payload["result"]["resources"]:
        if resource.get("format", "").upper() != "CSV":
            continue
        url = resource["url"]
        location = urlsplit(url)
        filename = unquote(location.path.rsplit("/", 1)[-1]).lower()
        if location.scheme == "https" and location.hostname == "data.gov.lv" and (SNAPSHOT.fullmatch(filename) or APARTMENT_SNAPSHOT.fullmatch(filename)):
            urls.append((filename, url))
    if not urls:
        raise ValueError(f"No supported VZD CSV found for {dataset}")
    return urls


def main():
    client = storage.Client()
    bucket = client.bucket(os.environ.get("PACIK_DATA_BUCKET", "pacik-lv-address-data"))
    for dataset in DATASETS:
        for filename, url in csv_resources(dataset):
            blob = bucket.blob(f"transactions/{filename}")
            if blob.exists(client):
                continue
            with tempfile.TemporaryDirectory() as work:
                source = Path(work) / filename
                with urlopen(url, timeout=120) as response, source.open("wb") as target:
                    shutil.copyfileobj(response, target, length=1024 * 1024)
                with source.open(encoding="utf-8-sig") as file:
                    header = file.readline()
                    if "DeaId" not in header:
                        raise ValueError(f"Unexpected VZD CSV header in {filename}")
                blob.upload_from_filename(source, if_generation_match=0, content_type="text/csv")
            logging.info("Imported official VZD resource %s", filename)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
