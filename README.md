# PACIK.LV

A free automated property valuation site for Latvia: apartments, private houses and land. Each lead
lands in Pipedrive with its valuation and sale timeframe.

- Live: https://pacik-address-api-581028202745.europe-west1.run.app/
- Owner: Lauris (real estate agent). Rules for contributors and AI assistants: [CLAUDE.md](CLAUDE.md).

## Repository

| Path | What |
|---|---|
| `index.html` | The website (single file). `address-api/index.html` must be an identical copy (CI checks it). |
| `address-api/app.py` | FastAPI backend: address search, valuation, CRM sync, serves the site. |
| `address-api/property_models.py` | House and land valuation models. |
| `address-api/crm.py` | Pipedrive sync. |
| `address-api/cadastre_indexer.py` | Cloud Run Job that builds `cadastre.db` from VZD XML (streaming). |
| `address-api/backtest*.py` | Time-based accuracy backtests. |
| `address-api/tests/` | Unit tests (`pytest`). |
| `firestore.rules` | Firestore security rules (deployed by API call, see docs/DEPLOYMENT.md). |
| `Dockerfile` (root) | nginx image of the static site (service `pacik-lv`). |
| `docs/` | Architecture, API, data, valuation, CRM, deployment, security, status, roadmap. |

## Run tests locally

```powershell
python -m venv ..\pacik-venv
..\pacik-venv\Scripts\pip install -r address-api\requirements.txt pytest httpx
cd address-api; ..\..\pacik-venv\Scripts\python -m pytest -q tests
```

The tests need no cloud access. Running the full API locally needs read access to the bucket
`pacik-lv-address-data` (about 9 GB of data is downloaded at start).

## Docs

[Status](docs/PROJECT_STATUS.md) · [Architecture](docs/ARCHITECTURE.md) · [API](docs/API.md) ·
[Data sources](docs/DATA_SOURCES.md) · [Valuation](docs/VALUATION_MODEL.md) · [CRM](docs/CRM.md) ·
[Deployment](docs/DEPLOYMENT.md) · [Security](docs/SECURITY.md) · [Roadmap](docs/ROADMAP.md) ·
[Changelog](CHANGELOG.md)
