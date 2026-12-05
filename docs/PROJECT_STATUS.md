# PACIK.LV — Project status

Last updated: 2026-12-05 (P0 audit; one production change: Firestore lead rule fix, see risk 1).

## Version deployed to production

| Cloud Run service | Revision | Image commit | Resources |
|---|---|---|---|
| `pacik-address-api` (site + API) | `pacik-address-api-00157-r5w` (2026-12-05 10:49 UTC) | `efa7a8b` = `main` HEAD | 4 vCPU, 16 GiB, min 0 / max 20 instances, CPU throttled |
| `pacik-lv` (nginx, static `index.html` from repo root) | `pacik-lv-00167-hzh` | `efa7a8b` | 1 vCPU, 512 MiB |

Both services are rebuilt automatically by Cloud Build triggers on every push to `main`
(`cloudrun-pacik-address-api-…`, `cloudrun-pacik-lv-…`), running as the default compute
service account. There is no staging environment and no approval gate before production.

## Done (verified 2026-12-05)

- Live API answers: `/api` 200, `/search` 200 (~0.7 s), `/valuation` 200 (~0.6 s), `/` serves the site.
- Data loaded in production: 611,071 addresses; 231,420 eligible apartment deals
  (historical VZD file `tg_darijumi_01012016-31102026.csv`, multi-object deals and share
  sales excluded); cadastre SQLite index with 11,910,934 records
  (building 1.61 M, premise_group 2.11 M, parcel 1.06 M, encumbrance 0.99 M, valuation 6.14 M).
- Apartment valuation: hierarchical comparables (same building → street → 500 m … 5 km),
  recency weighting, outlier trimming, confidence level and range
  (`selection_method = hierarchical_geo_recency_v12_vzd_cadastre_index`).
- Accuracy measured (2026-12-05, `address-api/backtest.py`, details in `docs/VALUATION_MODEL.md`):
  v13 (time-adjusted, ancillary-building fix) gives estimates for 94.3% of test sales,
  MdAPE 18.0%, median bias −4.1%; before: 78.5%, 21.3%, −15.4%.
- Safety guard: non-residential building returns 422 `building_type_mismatch` (verified on Purvciema iela 38, a school).
- Cadastre index job `pacik-cadastre-index`: latest execution 2026-12-04 19:36 succeeded
  (four earlier runs failed; superseded).
- Front end: home page, address autocomplete, 2-step form, result view; sale-timeframe options
  are the three approved ones (no "Ja saņemšu labu piedāvājumu").
- GitHub Actions: daily/production smoke tests (`pacik-smoke-tests.yml`), manual GCP diagnostics
  via Workload Identity Federation.

## Not done

- House and land valuation (API returns 422 `unsupported_property_type`). House/land deal files
  (`zvb_*`, `zv_*`) are uploaded to the bucket but not used.
- Pipedrive integration (no code, no secret in Secret Manager — Secret Manager is empty).
- Multi-step flow as separate views, contact validation, separate privacy/marketing consents,
  "not a certified valuation" disclaimer on the result.
- SS.COM / market listing layer (code path exists, `market/ss_listings.csv` absent → 0 records).
- `cadastre/property_features.csv` enrichment (absent → 0 records).
- Front end sends `city=Rīga` for every address (wrong outside Rīga).
- Automated tests in the repo (only live smoke checks); staging; rollback procedure; budget alerts.
- Documentation listed in CLAUDE.md §13 (this file is the first).

## Blockers and risks (by severity)

1. **FIXED 2026-12-05 — leads were being lost.** The front end writes `name` and `email` to
   Firestore `submissions`, but the security rule only allowed the keys
   `address, propertyType, area, condition, phone, sellingTime, createdAt, source`
   (`hasOnly`), so every submission was rejected (error only in the browser console).
   Firestore holds 9 submissions, the newest from 2026-10-15; submissions between then and the
   fix are not recoverable. The rule now lives in `firestore.rules` and allows optional
   `name` (1–100 chars) and `email` (3–200 chars); all other checks are unchanged.
   Deployed as ruleset `78a73f6b-c9aa-4f5b-8bcf-b9a3a32f4937` (2026-12-05 11:31 UTC);
   rollback: point release `cloud.firestore` back to `7b7b6e55-8cf7-456b-934d-28013805ec38`.
   Verified with the Firebase Rules test API (10 cases, no data written); a real form
   submission has not been made, to keep test data out of the lead store.
2. **GDPR:** Firestore database is in `nam5` (USA), holding phone numbers. Location cannot be
   changed in place; plan an EU database (e.g. `eur3`/`europe-west1`) or backend storage.
3. **Cost / cold start:** each new API instance downloads the 8.6 GB `cadastre.db` into `/tmp`
   (in-memory filesystem), which is why the service needs 16 GiB. Logs on 2026-12-05 01:24
   show OOM crashes at the previous 4 GiB limit. Cold starts are slow and expensive; the
   valuation only uses the cadastre index for evidence metadata (record count and dataset names). Options: query a slimmer
   index, mount the bucket, or move lookups to a small database.
4. **Performance:** `/search`, `/valuation`, `/building-*` scan 611 k addresses / 231 k deals
   linearly per request. Fine at low traffic; will not scale.
5. **Security:** CORS `*`; no rate limiting; many debug endpoints public
   (`/address-debug`, `/building-db-columns`, `/transaction-sample`, …); services run as the
   default compute service account (broad permissions).
6. **Process:** every push to `main` deploys straight to production (no tests, no staging).
   The trigger branch filter is the unanchored regex `main`, so any branch whose name
   contains "main" would also deploy; it should be `^main$`.
7. Two copies of `index.html` (repo root and `address-api/`) must be kept identical by hand;
   `address-api/SMOKE_TESTS.md` is outdated (mentions v3 method). Unused 3 MB PNG and JPEG
   live in `address-api/`.
8. Budgets: could not be read (Billing Budget API disabled / no permission) — unknown whether
   any budget alert exists.

## Tests run (2026-12-05)

- Live API probes listed under "Done" — all passed.
- Cloud inventory via `gcloud`: services, revisions, build triggers, builds (last 5 succeeded),
  job executions, bucket listing (18 objects, 9.4 GiB), Firestore rules and submission count.
- No unit tests exist to run.

## Next tasks

1. Confirm the next real lead appears in Firestore; move lead storage to an EU location / backend.
2. Add a staging service and a test step before production deploys.
3. P1: fix the front end city bug, then house and land models (see VALUATION_MODEL.md next steps).
4. Reduce API memory/cold start (cadastre index strategy).
5. P2/P3: multi-step front end with consents and disclaimer; Pipedrive via backend + Secret Manager.
