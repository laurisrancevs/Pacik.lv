"""Data refresh tests with an in-memory bucket and fake data.gov.lv (no network)."""
import io
import json
from datetime import datetime, timezone

import data_refresh as dr

NOW = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)


class Blob:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def exists(self):
        return self.name in self.store

    def download_as_text(self):
        return self.store[self.name].decode("utf-8")

    def upload_from_string(self, data, content_type=None):
        self.store[self.name] = data.encode("utf-8") if isinstance(data, str) else data

    def delete(self):
        self.store.pop(self.name, None)

    def open(self, mode):
        store, name = self.store, self.name

        class Writer(io.BytesIO):
            def close(self_inner):
                store[name] = self_inner.getvalue()
                super().close()
        return Writer()


class Bucket:
    def __init__(self):
        self.store = {}

    def blob(self, name):
        return Blob(self.store, name)


HEADERS = {
    "tg_darijumi_": '"DeaId","ObjType","Std","DeaDate","DeaAmount","PregShareParts","PregNrOfShares","FlatCount","FlatTotalArea"',
    "tg_koordinatas_": '"PregCadNr","DeaId","DdN","DdE"',
    "zvb_darijumi_": '"DeaId","Std","DeaDate","DeaAmount","BuiCadNr","BuiUtCode","BuiTotalArea","ParTotalArea","ParCount"',
    "zvb_koordinatas_": '"BuiCadNr","DeaId","DdN","DdE"',
    "zv_darijumi_": '"DeaId","Std","DeaDate","DeaAmount","ParTotalArea","PurCode"',
    "zv_vertibu_zonas_un_koordinatas_": '"ParCadNr","DeaId","DdN","DdE"',
}


def csv_bytes(prefix, rows):
    return ("﻿" + HEADERS[prefix] + "\n" + "x\n" * rows).encode("utf-8")


def site(end="31122026", rows=2000, broken=None):
    files = {f"{p}01012016-{end}.csv": csv_bytes(p, rows if p != broken else 10) for p in HEADERS}
    packages = {}
    for key, (dataset, prefix, _, _) in dr.SOURCES.items():
        name = f"{prefix}01012016-{end}.csv"
        packages.setdefault(dataset, {"resources": []})["resources"] += [
            {"format": "CSV", "url": f"https://data.gov.lv/x/{name}", "last_modified": f"stamp-{end}"},
            {"format": "XLSX", "url": f"https://data.gov.lv/x/{prefix}{end}.xlsx", "last_modified": "s"}]
    fetch_json = lambda url: {"result": packages[url.rsplit("=", 1)[-1]]}
    open_url = lambda url: io.BytesIO(files[url.rsplit("/", 1)[-1]])
    return fetch_json, open_url


def test_first_run_updates_all_and_writes_manifest():
    bucket = Bucket()
    fetch_json, open_url = site()
    report = dr.run(bucket, now=NOW, fetch_json=fetch_json, open_url=open_url)
    assert report["changed"] and all(v.startswith("updated") for v in report["sources"].values())
    manifest = json.loads(bucket.store[dr.MANIFEST_BLOB])
    assert manifest["house_deals"]["blob"] == "transactions/2026-12-14/zvb_darijumi_01012016-31122026.csv"
    assert manifest["house_deals"]["rows"] == 2000
    assert dr.blob_name(dr.load_manifest(bucket), "land_deals") == "transactions/2026-12-14/zv_darijumi_01012016-31122026.csv"


def test_second_run_is_unchanged():
    bucket = Bucket()
    fetch_json, open_url = site()
    dr.run(bucket, now=NOW, fetch_json=fetch_json, open_url=open_url)
    report = dr.run(bucket, now=NOW, fetch_json=fetch_json, open_url=open_url)
    assert not report["changed"] and set(report["sources"].values()) == {"unchanged"}


def test_shrunken_file_is_rejected_and_old_one_kept():
    bucket = Bucket()
    fetch_json, open_url = site()
    dr.run(bucket, now=NOW, fetch_json=fetch_json, open_url=open_url)
    fetch_json, open_url = site(end="31012027", rows=2000, broken="zvb_darijumi_")
    report = dr.run(bucket, now=NOW, fetch_json=fetch_json, open_url=open_url)
    assert report["sources"]["house_deals"].startswith("rejected")
    manifest = dr.load_manifest(bucket)
    assert manifest["house_deals"]["blob"].endswith("31122026.csv")
    assert manifest["land_deals"]["blob"].endswith("31012027.csv")
    assert "transactions/2026-12-14/zvb_darijumi_01012016-31012027.csv" not in bucket.store


def test_missing_column_rejected_and_legacy_names_without_manifest():
    assert dr.blob_name(dr.load_manifest(Bucket()), "apartment_deals") == "transactions/tg_darijumi_01012016-31102026.csv"
    bucket = Bucket()
    fetch_json, open_url = site()
    original = HEADERS["zv_darijumi_"]
    HEADERS["zv_darijumi_"] = '"DeaId","Std"'
    try:
        fetch_json, open_url = site()
        report = dr.run(bucket, now=NOW, fetch_json=fetch_json, open_url=open_url)
    finally:
        HEADERS["zv_darijumi_"] = original
    assert "missing columns" in report["sources"]["land_deals"]
