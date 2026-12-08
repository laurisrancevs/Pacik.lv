# CLAUDE.md — PACIK.LV project rules and context

Read this file at the start of every session. Verified current system state always overrides anything written here; update this file when it changes.

## 1. Working agreement

- The owner (Lauris) is a real estate agent, not a programmer. Communicate with him in **Latvian**, briefly, with minimal technical detail. Code, commits and technical docs are in English.
- Work autonomously: write, fix and test code; use git, terminal and cloud CLIs. Do not stop after every small step.
- Analyse existing code before changing it. Do not rebuild from scratch. Do not delete working solutions or data.
- Never claim something is done unless it was actually verified (tests run, endpoint called, deployment checked).
- After each major step, report in Latvian: what was done, files changed, tests and results, commit/PR, whether deployed, what remains, whether the owner is needed.
- Ask for approval only for: missing access or authentication, payments or paid services, risk of production data loss, significant business decisions, irreversible changes, production deployment approval.
- Never ask the owner to paste passwords, API keys or service account JSON. Never commit secrets. Use Secret Manager, Workload Identity Federation, short-lived credentials.
- Do not claim to keep working in the background if the environment does not support it.

## 2. Product

PACIK.LV is a free automated property valuation platform for Latvia (apartments, private houses, land). Business goal: identify likely sellers before they list on SS.COM, capture contact details and sale motivation, and push leads into Pipedrive CRM. Long term it should be sellable to other agents and companies (B2B). A separate "PACIK AI Agent" is a future product: design for it, but do not build it before the core product is stable.

Domains owned: `pacik.lv`, `parcik.lv`. Grammatically correct Latvian is "par cik". On 2026-12-06 the owner asked to launch the site publicly on **pacik.lv** (www.pacik.lv redirects there); see `docs/DEPLOYMENT.md`. Do not change domain configuration further without the owner's agreement.

## 3. Infrastructure (as last known; verify)

- GitHub: `laurisrancevs/Pacik.lv`, main branch `main`. Known backend file: `address-api/app.py`.
- Google Cloud project `pacik-lv` (number `581028202745`), region `europe-west1`.
- Cloud Run service `pacik-address-api`: https://pacik-address-api-581028202745.europe-west1.run.app (also serves the current single-page website).
- Cloud Storage bucket `pacik-lv-address-data`.
- PACIK AI Agent (since 2026-12-08): Cloud Run `pacik-ai-agent` (private, IAM + `agent-api-token`), data in `gs://pacik-lv-ai-agent-private`, code in `ai-agent/`, progress in `PROGRESS.md`. Deployed manually, not by push.
- Cloud Run Job `pacik-cadastre-index` (had historical failed runs; check the latest executions before treating errors as current).
- Developer Connect link to GitHub and Artifact Registry in `europe-west1` were set up earlier; check they still work.
- Backend is Python (Uvicorn was used); confirm the actual framework in the repo.

## 4. Data (last known, not guaranteed current)

| Category | Records |
|---|---:|
| Address records | 611,071 |
| Cadastre records | 11,910,934 |
| Historical apartment deals | 231,420 |

Sources: VZD open data via https://data.gov.lv/ and https://www.vzd.gov.lv/. Known files: `aw_eka.csv`, `building.zip` (~242 MB, 42 XML files), `tg_koordinatas_01012016-31102026.csv`, `tg_darijumi_01012016-31102026.csv`, `zvb_koordinatas_01012016-31102026.csv`, `zvb_darijumi_01012016-31102026.csv` (deals 2016-01-01 to 2026-10-31).

Rules:
- Do not assume column structures; inspect the real files and join keys.
- Process `building.zip` with streaming/iterative XML parsing; never load the whole archive or all XML into memory.
- Check the coordinate system of each source and transform correctly.
- Build a repeatable refresh pipeline (new version detection, integrity checks, validation, dedup, versioning, logs, failure alerts).
- Not every VZD deal is an arm's-length market sale. Use documented filters for relative deals, fractional shares, bundled multi-property deals, outlier prices, incomplete data. No arbitrary exclusions.

## 5. Valuation (AVM)

- Based on real data, never invented prices. If data is insufficient, say so honestly.
- Separate models per type: apartments (same-building and nearby comparables, time adjustment), houses (avoid double counting land when a comparable already includes it), land (separate building land, agricultural, forest, other).
- Output: estimated value, min and max plausible value, price per m² where applicable, number of comparables, confidence level, rationale, data freshness date.
- Choose the model by accuracy, maintenance cost and performance (comparable sales, weighted median, robust regression, hedonic, gradient boosting, geospatial, hybrid). Test with a time-based train/test split, avoid leakage, report MAE and median absolute percentage error by property type, region and price band.
- Listing prices (SS.COM or others) are **not** transaction prices and a vanished listing does not mean sold. Keep them as a separate data category. Only use legal sources: check terms of use, database rights, privacy and technical limits; never bypass access protection; tell the owner if paid access or a contract is needed. Design the schema for multiple market data sources.
- Result pages must state this is an automated informational estimate, not a certified valuation.

## 6. Frontend requirements

- Modern, premium but not flashy; mobile-first; fast; accessible; SEO; correct Latvian. Realistic Riga cityscape background. Keep existing good design elements.
- Home headline: "Uzzini, par cik vari pārdot savu īpašumu!"; subtext: "Saņem bezmaksas sava nekustamā īpašuma tirgus vērtības aprēķinu."; CTA: "Uzzināt īpašuma vērtību".
- Each step opens as a **separate page or view** (not one long scrolling form), with a progress indicator.
  1. Property info: type, then apartment (address, area, rooms, floor, condition), house (address, house area, land area, condition, others), land (address/location, area, land type, others). Address autocomplete; do not ask for what VZD data already provides.
  2. Contact info: name, phone, email, validated; explain purpose; separate privacy and marketing consents.
  3. Result: estimated value, range, short explanation, option to contact a specialist. Then ask "Vai apsver sava īpašuma pārdošanu?" with exactly: "Tikai interesējos" / "Apsveru pārdošanu tuvāko 3–6 mēnešu laikā" / "Vēlos pārdot tuvākajā laikā". Do **not** include the removed option "Ja saņemšu labu piedāvājumu". Store the answer and send it to the CRM.

## 7. Pipedrive

- Owner uses Pipedrive (last known plan Lite); check API limits for the plan.
- Auto-create leads with: name, phone, email, property type, city/municipality, exact address, area, rooms, condition, estimated value and range, desired price if given, sale motivation, timeframe, potential commission (EUR and %) if computable, source PACIK.LV, submission date, consent info.
- Priority: HOT (wants to sell soon), WARM (3–6 months), COLD (just interested).
- Check whether follow-up activities can be auto-created (existing types: Aukstais zvans, Atkārtots zvans, Tikšanās ar īpašnieku, Īpašuma apskate, Follow-up).
- Prevent uncontrolled duplicates on repeat submissions. API key only in Secret Manager. Use a test pipeline/data, never pollute the production CRM with fake leads.

## 8. API

- Keep existing endpoints that work and are used by the frontend; version new ones. Suggested (not confirmed) endpoints: `/health`, `/api/v1/address/search`, `/api/v1/property/details`, `/api/v1/valuation/{apartment,house,land}`, `/api/v1/leads`, `/api/v1/market/statistics`. Verify the real ones first.
- Priorities: accuracy, stability, low infra cost, speed, easy maintenance, scalability. Do not adopt a technology (PostGIS, Redis, DuckDB, etc.) without a reason.

## 9. Security and GDPR

HTTPS; server-side validation; rate limiting; anti-spam; XSS/SQL injection protection; correct CORS; Secret Manager; least-privilege IAM; retention periods and deletion; privacy policy; consent logging; cookie management if needed; backups; no personal data in public logs; authenticated admin panel only. Legal texts must be reviewed against Latvian and EU rules before public launch.

## 10. Deployment and cost

- Workflow: dev branch → changes → tests → security checks → staging → verify → pull request → production deploy only after approval → health check → rollback if needed. Prefer GitHub Actions or Cloud Build with Workload Identity Federation.
- Never take irreversible actions, delete production data, enable paid services or materially raise costs without approval.
- Keep infra lean; review Cloud Run CPU/RAM, min/max instances, cold starts, storage and processing costs. Provide monthly cost estimates for 1,000 / 10,000 / 100,000 visitors with stated assumptions, plus budget alerts.

## 11. Testing

Unit, integration, API, end-to-end, data quality, valuation accuracy, load, security and mobile tests. Verify the full path: home → property type → address → property data → contacts → valuation → sale motivation → CRM. Cover edge cases: nonexistent address, incomplete VZD data, wrong area, bad phone or email, too few comparables, very expensive or cheap property, API error, CRM down, repeat submission, interrupted flow.

## 12. Priorities

- **P0** Audit: repo, access, Cloud Run production version, Storage data, API, unfinished features, risks; document the real state.
- **P1** Finish valuation: improve apartments, integrate house and land deals, verify address–cadastre linking, separate models, accuracy testing.
- **P2** Frontend: home page, full multi-step flow, mobile quality, result page, sale-motivation step.
- **P3** Pipedrive integration, priorities, duplicate control.
- **P4** Market data (SS.COM and legal alternatives).
- **P5** Commercial launch: security, GDPR, SEO, analytics, performance, monitoring, automated deployment, backups, production tests.
- **P6** Admin panel, PACIK AI Agent, market reports, B2B, more data sources and property types.

## 13. Documentation to maintain

`README.md`, `CLAUDE.md`, `docs/ARCHITECTURE.md`, `docs/PROJECT_STATUS.md`, `docs/ROADMAP.md`, `docs/DATA_SOURCES.md`, `docs/VALUATION_MODEL.md`, `docs/DEPLOYMENT.md`, `docs/API.md`, `docs/SECURITY.md`, `CHANGELOG.md`. Reuse existing equivalents instead of duplicating. `PROJECT_STATUS.md` must always state: done, in progress, not done, blockers, tests run, next tasks, version deployed to production. Update docs after each significant milestone.

## 14. Definition of "ready" (first commercial version)

Site opens; user can choose apartment, house or land; address search works; real data is used; all three types get a justified valuation or a clear insufficient-data message; accuracy is measured and documented; contact info and sale motivation collected; lead lands in Pipedrive automatically; mobile works; system is secure; data is refreshable; costs are controlled; automated tests exist; errors are logged; rollback is possible; technical docs written; the full customer path is verified in production.

## 15. Competitors (inspiration only; never copy protected code, design or content; verify current features first)

NiCena.lv (API offered at ~300 EUR/month, focused on apartments), UNTU.lt, RE-Leads AI Listings, K2.
