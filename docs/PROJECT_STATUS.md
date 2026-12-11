# PACIK.LV — Project status

Last updated: 2026-12-06.

## Version deployed to production

| Cloud Run service | Image commit | Resources |
|---|---|---|
| `pacik-address-api` (site + API) | `main` HEAD (see `git log`; the revision is set by the Cloud Build trigger) | 2 vCPU, 6 GiB, min 0 / max 20 instances, CPU throttled (resized 2026-12-06; ~2.4 GB used after start, cold start ~45 s) |
| `pacik-lv` (nginx, static `index.html` from repo root) | `main` HEAD | 1 vCPU, 512 MiB |

Firestore: the site uses database `pacik-eu` (europe-west1), whose rules release is `cloud.firestore/pacik-eu`
(ruleset `4e6179e8-3f3c-433d-b530-95c63ed271d1` since 2026-12-11, adds optional `flowVariant` A/B; rollback `88acf6f6-30f7-4eb3-a7bb-b68927658916`). Release `cloud.firestore` (old US database) stays on the deny-all ruleset `f049cf74-b4db-42f8-883e-2f2227cda9d8`. Older history: The old US `(default)` database (release `cloud.firestore`) → ruleset `0c7987a5-9468-4801-9600-aab8f0232ffa`
(2026-12-05 12:46 UTC; adds optional `landArea`, `landType`; rollback `643b3366-c053-4764-adac-37a73ee1f4dd`). The rules are kept in `firestore.rules`; they are deployed by API call, not by CI.

Both Cloud Run services are rebuilt automatically by Cloud Build triggers on every push to `main`
(`cloudrun-pacik-address-api-…`, `cloudrun-pacik-lv-…`). There is no staging environment.

Public site since 2026-12-06: **https://pacik.lv** (Firebase Hosting → Cloud Run `pacik-address-api`);
`www.pacik.lv` redirects there. See docs/DEPLOYMENT.md.

## Done 2026-12-06

- Site launched on pacik.lv with a managed certificate; www redirect.
- Result page: central value with a range bar, a "why a range" note, a map of comparable sales
  (building address only for apartments, none for houses/land) and a local price trend chart.
  Home: data facts band. Share image and Open Graph / canonical tags.
- Final thank-you view. The "Piesakies konsultācijai" links open a short contacts-only form
  (`kind: "consultation"` submission → WARM Pipedrive lead with a call activity).
- Privacy policy published at `/privatums` (controller: Lauris, infoparcik@gmail.com; not yet
  reviewed by a lawyer). Consent version 2026-12-06.
- Monthly retention job (Cloud Scheduler `pacik-lead-retention` → `/internal/retention`, OIDC).
- Cold start cut from ~3.5 min to ~45 s: the 8.6 GB cadastre DB is no longer downloaded
  (`LOAD_CADASTRE_DB=1` restores it); service resized from 4 vCPU / 16 GiB to 2 vCPU / 6 GiB.
- CORS limited to the site's origins; security headers (HSTS, nosniff, frame DENY, referrer, permissions).
- INFO logs reach Cloud Logging.
- buildings.db rebuilt with the main building per address.

## Done (verified 2026-12-05)

- Live API: `/api`, `/search`, `/valuation`, `/` respond. Data: 611,071 addresses; 231,420 eligible
  apartment deals; cadastre SQLite index with 11,910,934 records.
- Apartment valuation `hierarchical_geo_recency_v13_time_adjusted`:
  - quarterly market price index;
  - sales-based fallback when the stored building is a shed or garage;
  - city-aware address match;
  - honest ranges.
- Backtest (`address-api/backtest.py`, `docs/VALUATION_MODEL.md`), 2,000 sales from 2025-11 to 2026-10:

  | | Before | Now |
  |---|---:|---:|
  | Coverage | 78.5% | 99.0% |
  | MdAPE | 21.3% | 18.1% |
  | Median bias | −15.4% | −4.2% |
  | Actual price in shown range | 18.5% | 49.2% |

- Lead capture fixed. Since 2026-10-15, every submission was rejected by the Firestore rule (see history).
- Front end, 3 steps with a progress bar:
  1. Property: type, area, condition.
  2. Contacts: phone validated and normalised to `+371…`, optional e-mail validated, privacy consent
     required, marketing consent optional, consent version stored.
  3. Result: range, comparables, price/m², confidence, disclaimer "not a certified valuation";
     then the sale question with exactly the three approved options, stored in `leadEvents`
     with the estimate; consultation requests are also stored.
- City: the front end sends the settlement or parish from the selected address. It used to send "Rīga" for every address.
- Home copy as specified: "Uzzini, par cik vari pārdot savu īpašumu!", the subtext and "Uzzināt īpašuma vērtību".
- GitHub Actions:
  - production smoke tests, on push and daily;
  - unit tests (`address-api/tests`, pytest) on every push, which also check that both `index.html` copies match;
  - manual GCP diagnostics.
- Performance and SEO:
  - The hero image is a 263 KB WebP (was a 3 MB PNG). It is preloaded and cached for a week.
  - Meta description, Open Graph, theme colour, favicon and JSON-LD added.
- Security:
  - Diagnostic endpoints return 404 unless `PACIK_DEBUG_ENDPOINTS=1`.
  - Per-IP rate limits: `/search` 120/min, `/valuation` 30/min. The site shows a Latvian message on 429.
  - Verified live 2026-12-05 on revision `pacik-address-api-00160-hrx` (commit `4fad976`).

- House and land valuation (2026-12-05): `/valuation` with `property_type=Privātmāja` (+ optional
  `land_area`) or `Zeme` (+ `land_type` = building/agricultural/forest/other). Comparable-sales models
  from VZD `zvb_*`/`zv_*` deals; backtest MdAPE 38.5% houses / 39.6% land (high confidence 20.7% / 26.9%).
  The form asks house area + land area, or land area + land type. See docs/VALUATION_MODEL.md.

- Pipedrive lead sync live and verified end to end on 2026-12-06 with the owner's test lead (docs/CRM.md).

- Leads moved to the EU database `pacik-eu` on 2026-12-06 (17 documents copied and verified; live write
  and CRM sync verified). With the owner's approval the US `(default)` copy was deleted the same day
  (17 documents, only after checking each exists in the EU), and that database is locked with deny-all
  rules (`firestore-default-deny.rules`, ruleset `f049cf74…`; previous `0c7987a5…`).

## Not done

- Pipedrive: no commission calculation; no reconciliation job for leads whose sync failed (docs/CRM.md).
- Privacy policy: lawyer review.
- Market listings layer: SS.COM not pursued (owner decision 2026-12-06).
- Rooms/floor not collected or used by the model; condition collected but not used.
- Staging environment.
- Content-Security-Policy (inline scripts first need moving out of `index.html`).
- Static front end on the CDN, so the page opens instantly even while the API cold-starts.

## Data sources (checked 2026-12-05)

- **VZD open data on data.gov.lv**: CC BY 4.0 with attribution to VZD. This is the legal route for
  transactions and cadastre data, and it is what PACIK uses. The old NĪTIS market dataset is
  available only until the end of 2026; plan the move to the successor "Darījumi ar …" datasets.
- **kadastrs.lv portal**: robots.txt disallows the object pages and blocks AI crawlers. Do not scrape it; use the open data.
- **cenubanka.lv** (SIA City24): the terms explicitly forbid web scraping, commercial use needs a
  written agreement, and robots.txt is `Disallow: /`. Its base data is the same VZD data. Not used.
- **ss.com**: the rules have no explicit scraping ban, but they restrict "obtaining user data", and there is
  no data API or licence (the `/lv/api/` page is only an embed widget). Use it only with written permission from SS.

## Blockers and risks

1. **Data deadline:** VZD keeps the old deal datasets only until the end of 2026; the refresh must move
   to the successor datasets (docs/DATA_SOURCES.md).
2. **Cold start:** min 0 instances; since 2026-12-09 Cloud Scheduler `pacik-site-warmup` calls `/health`
   every 5 min (owner approved) so an instance normally stays warm. With CPU throttling the idle instance
   is not billed (~0.10 USD/month for the job). Cloud Run may still recycle an instance now and then, so
   an occasional ~45 s wait remains possible; min 1 instance (30–40 USD/month) would remove it.
3. **Performance:** apartment valuation still scans 611k addresses and 231k deals per request (0.5–2 s).
4. **Security:** the rate limit is per instance, not global; services run as the default compute
   service account.
5. **Process:** push to `main` deploys straight to production (no staging).
6. Two copies of `index.html` (repo root and `address-api/`) must stay identical.

## History

- 2026-12-05: Firestore rule rejected all leads since 2026-10-15. Nine submissions exist, and the
  ones in between are lost. Rule fixed (ruleset `78a73f6b…`), then extended for consents and
  `leadEvents` (ruleset `643b3366…`). Rollback: point release `cloud.firestore` at the previous ruleset.

## Tests run (2026-12-05)

- Firebase Rules test API: 21/21 cases (incl. landArea/landType) (new form, legacy cached form, consent required, removed sale option rejected, unknown submission rejected, no reads/updates). No data written.
- Browser test of the 3-step flow against the live API, with Firebase writes stubbed: validation messages, payloads, sale and consultation events, and mobile layout at 375 px.
- Local valuation smoke tests: 7/7, including the Limbaži city case and the school guard.
- Backtests listed above.

## Next tasks

1. Move the data refresh to the VZD successor datasets before 2026-12-31.
2. Serve the static page from the CDN (the warm-up ping covers most cold starts).
3. Pipedrive: reconciliation job; commission once the owner gives the rate.
4. Valuation: use condition/floor; house material; separate calibration window.
5. Staging service and CSP.
