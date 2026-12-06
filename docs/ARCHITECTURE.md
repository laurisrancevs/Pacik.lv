# PACIK.LV — Architecture

Last updated: 2026-12-06.

```
Browser (index.html)
  ├─ GET /search, GET /valuation ──────────────► Cloud Run "pacik-address-api" (FastAPI, europe-west1)
  ├─ addDoc submissions / leadEvents ──────────► Firestore DB pacik-eu (europe-west1)  ◄── rules: create-only
  └─ POST /api/v1/leads/{id}/sync ─────────────► pacik-address-api ── reads Firestore ──► Pipedrive API
                                                      │                                  (token: Secret Manager)
                                                      └─ at start: downloads data from GCS bucket
                                                         pacik-lv-address-data
Cloud Run Job "pacik-cadastre-index" ── VZD XML zips in GCS ──► cadastre/cadastre.db in GCS
Cloud Run "pacik-lv" (nginx) ── static copy of index.html (secondary)
```

## Components

- **Website** (`index.html`): one page with a 3-step wizard: property → contacts → result plus the
  sale question. The page talks to the API and writes leads straight to Firestore with the Firebase
  web SDK. The rules allow only well-formed creates; nobody can read, update or delete.
- **API** (`address-api/app.py`, FastAPI and Uvicorn, Python 3.12). At start (lifespan) it loads:
  - the address register (`aw_eka.csv`, 611k rows) into memory;
  - `buildings.db` (SQLite) to local disk;
  - apartment deals (`transactions/TG.csv`) into memory, plus a quarterly price index;
  - house and land deals (`zvb_*`, `zv_*`) into `HouseModel` / `LandModel` (about 15 s);
  - `cadastre/cadastre.db` (8.6 GB SQLite), downloaded to local disk. This is what makes cold starts
    slow and needs the 16 GiB memory (the disk is in-memory on Cloud Run).
- **Valuation**: apartments use comparable sales in the same building, then the street, then nearby,
  time-adjusted (`hierarchical_geo_recency_v13_time_adjusted`). Houses and land use the ring-search
  comparable models in `property_models.py`. See VALUATION_MODEL.md.
- **CRM sync** (`crm.py`): server-side, idempotent, one Pipedrive lead per submission. See CRM.md.
- **Data refresh**: manual today. New VZD files are uploaded to the bucket and the service restarts.
  `cadastre_indexer.py` rebuilds `cadastre.db` as a Cloud Run Job. See DATA_SOURCES.md.

## Runtime settings (pacik-address-api)

4 vCPU, 16 GiB, min 0 / max 20 instances, CPU throttled outside requests. Service account:
`581028202745-compute@developer.gserviceaccount.com` with these roles:
- Artifact Registry writer;
- logging;
- Cloud Run admin;
- `datastore.user` (Firestore);
- secret accessor on `pipedrive-api-token` only.

## Known architectural debts

1. The cadastre DB download makes cold starts slow (minutes) and needs a lot of memory. Move the
   lookups to a smaller pre-extracted table, or to a mounted bucket / Cloud SQL, only if cost justifies it.
2. Done 2026-12-06: leads moved to the EU database `pacik-eu` (europe-west1). The old US `(default)`
   database still holds the pre-migration copy until the owner approves deleting it.
3. There is no staging service; every push to `main` deploys to production.
4. `app.py` is a 2,100-line module; split it into routers when it next needs bigger changes.
