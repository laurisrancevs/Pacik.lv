# PACIK AI Agent

A private tool for the agent. It ranks likely property sellers and explains every score.
Phase 1 (MVP) is deterministic code with no LLM. Nothing contacts owners automatically.

## What it does

| Function | Where |
|---|---|
| Import from legal sources (modular connectors, legal status per source) | `pacik_agent/sources.py` |
| Listing DB: properties, listings, price history, import log, audit log (`tenant_id` everywhere) | `pacik_agent/store.py` |
| Deduplication across sources, relisting detection, "removed" ≠ sold | `pacik_agent/pipeline.py` |
| Private vs agent seller (rules + confidence + evidence), urgency phrases, sensitive words ignored | `pacik_agent/classify.py` |
| PACIK market value via the live `/valuation` API (cached 30 days), commission | `pacik_agent/valuation.py` |
| Seller-motivation score 0–100 with written reasons, HOT/WARM/COLD, next action | `pacik_agent/scoring.py` |
| JSON API + dashboard (Latvian, mobile) | `pacik_agent/api.py`, `pacik_agent/static/dashboard.html` |
| CLI | `python -m pacik_agent.cli import-csv FILE / import-submissions / top / rescore` |

### Data sources

| Source | Status |
|---|---|
| Authorised CSV export / partner feed | **Connected.** Every row needs `authorized_source=true`. |
| PACIK.LV valuation leads (Firestore `pacik-eu`, privacy consent only) | **Connected.** The service account needs `roles/datastore.viewer`. |
| SS.COM | Not used (owner decision 2026-12-06). |
| Facebook Marketplace / groups | Not connected: Meta's terms forbid automated collection, and there is no API. |
| City24 / cenubanka.lv | Not connected: needs a written agreement. |
| Pipedrive (read, duplicate check) | Phase 2. The existing site sync already pushes PACIK.LV leads. |

### Score (model `seller-motivation-v1`)

The score starts at 10 base points, then adds or subtracts:

- Owner seller: up to +20, scaled by confidence. Agent listing: up to −30.
- Days on market: +6 from 30 days, +12 from 60, +18 from 120.
- Price cut: +2 per %, at most +20. Two or more cuts: +5 more.
- Relisted: +10.
- Asking price more than 15% above the PACIK estimate: +8. More than 10% below it: +6.
- Urgency wording in the listing: +12.
- The owner's own answer on PACIK.LV: +45 "sell soon", +30 "3–6 months", +5 "just curious".
- Call outcomes: callback +10, interested +25, not interested −40, has an agent −50, signed −100.
- Listing removed: −25.

The total is capped to 0–100. HOT is 70 or more, WARM is 45 or more.

The weights are hand-set. Recalibrate them once there are about 100 recorded call outcomes.

Commission uses `AGENT_COMMISSION_RATE` (default 3%). This is an assumption: the owner has not set a rate yet.

## Run locally

```powershell
cd ai-agent
pip install -r requirements.txt pytest httpx
python -m pytest -q tests
python -m pacik_agent.cli import-csv sample_data/DEMO_listings.csv
python -m uvicorn pacik_agent.api:app --port 8765
```

`sample_data/DEMO_listings.csv` holds **made-up demo data**, marked `is_demo=true`. The dashboard flags these rows as DEMO.

## Deploy (prepared, not yet deployed)

This creates a separate Cloud Run service. It does not touch `pacik-address-api` or the website.

```powershell
gcloud secrets create agent-api-token --replication-policy=automatic   # then add a random value as a version
gcloud run deploy pacik-ai-agent --source ai-agent --region europe-west1 `
  --no-allow-unauthenticated --max-instances 1 --min-instances 0 --memory 512Mi --cpu 1 `
  --set-env-vars AGENT_DB_GCS=gs://pacik-lv-address-data/agent/agent.db,FIRESTORE_DATABASE=pacik-eu `
  --set-secrets AGENT_API_TOKEN=agent-api-token:latest
```

- **`--max-instances 1` is required.** The SQLite file is mirrored to Cloud Storage, and a second instance could overwrite it. A generation precondition makes such a write fail rather than lose data.
- **Access** has two layers: IAM (no public invoker) and the bearer token. To open the dashboard from a browser, either use `gcloud run services proxy pacik-ai-agent --region europe-west1`, or put IAP in front. The service refuses API calls if `AGENT_REQUIRE_AUTH=1` (set in the Dockerfile) and no token is configured.
- **Cost:** about 0 € while idle (min 0). Storage is a few MB.

## Next (phase 2)

- Gemini (Vertex AI) for text classification next to the rules, call scripts and message drafts.
- Pipedrive read and duplicate check, and creating leads after the agent approves.
- Telegram daily plan at 07:00 Riga time, via Cloud Scheduler.
- Recalibrate the weights from call outcomes.
