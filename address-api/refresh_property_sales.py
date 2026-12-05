"""Cloud Run job entry point for publishing a validated property-sales snapshot."""
import logging
import os
from tempfile import TemporaryDirectory

from google.cloud import storage

from property_sales import build_index, current_snapshots


def main():
    client = storage.Client()
    bucket = client.bucket(os.environ.get("PACIK_DATA_BUCKET", "pacik-lv-address-data"))
    sources, coordinates = current_snapshots(client.list_blobs(bucket, prefix="transactions/"))
    if set(sources) != {"house", "land"}:
        raise RuntimeError("Both VZD house and land snapshots are required")

    destination = bucket.blob("transactions/property-sales.sqlite")
    previous = bucket.get_blob(destination.name)
    versions = {kind: f"{blob.name}#{blob.generation}" for kind, blob in sources.items()}
    versions.update({
        f"{kind}_coordinates": f"{blob.name}#{blob.generation}" for kind, blob in coordinates.items()
    })
    versions["index_schema"] = "2"
    if previous and previous.metadata == versions:
        logging.info("VZD snapshots are already indexed")
        return

    with TemporaryDirectory() as work:
        path = os.path.join(work, "sales.sqlite")
        def streams(blobs):
            return {
                kind: lambda blob=blob: blob.open("rt", encoding="utf-8-sig", newline="")
                for kind, blob in blobs.items()
            }

        counts = build_index(path, streams(sources), streams(coordinates))
        destination.metadata = versions
        destination.upload_from_filename(
            path, if_generation_match=int(previous.generation) if previous else 0,
            content_type="application/vnd.sqlite3",
        )
    logging.info("Published eligible VZD sales: %s", counts)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
