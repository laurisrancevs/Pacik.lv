"""Keep the SQLite file durable on Cloud Run by mirroring it to Cloud Storage.

Cloud Run disks are temporary. On start the DB is downloaded from
AGENT_DB_GCS (gs://bucket/path.db) if it exists; after every write request it is
uploaded again. This is safe only with ONE instance (deploy with max-instances=1),
which is enough for one agent; the multi-company version moves to a database server.
Uploads use a generation precondition so two writers can never silently overwrite
each other: a conflicting upload fails loudly instead.
"""
import logging
import os
import threading
from pathlib import Path

from .store import Store

logger = logging.getLogger("pacik_agent.storage")
_generation = {"value": None}
_lock = threading.Lock()  # requests run in a thread pool; one upload at a time


def _blob():
    uri = os.environ.get("AGENT_DB_GCS", "")
    if not uri.startswith("gs://"):
        return None
    from google.cloud import storage
    bucket, _, name = uri[5:].partition("/")
    return storage.Client().bucket(bucket).blob(name)


def open_store() -> Store:
    path = os.environ.get("AGENT_DB_PATH", str(Path(__file__).resolve().parents[1] / "data" / "agent.db"))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    blob = _blob()
    if blob is not None:
        if blob.exists():
            blob.reload()
            blob.download_to_filename(path)
            _generation["value"] = blob.generation
            logger.info("downloaded agent DB generation %s", blob.generation)
        else:
            _generation["value"] = 0  # create-only precondition
    return Store(path)


def persist(store: Store):
    blob = _blob()
    if blob is None:
        return
    with _lock:
        store.checkpoint()
        blob.upload_from_filename(store.path, if_generation_match=_generation["value"])
        blob.reload()
        _generation["value"] = blob.generation
