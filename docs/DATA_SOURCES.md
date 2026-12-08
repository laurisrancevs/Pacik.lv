# PACIK.LV — Data sources

Last checked: 2026-12-08.

## In use (VZD open data, CC BY 4.0, attribution "Valsts zemes dienests")

| File in bucket `pacik-lv-address-data` | Content | Used by |
|---|---|---|
| `aw_eka.csv` | Address register: 611,071 addresses with VARIS code, LKS-92 and WGS84 coordinates | search, all models |
| `buildings.db` | Main building per address code (residential first, then largest): use, year, floors, area, wear. Built by `address-api/build_buildings_db.py` from `building.zip`. The previous version is in `backup/buildings-20261205.db` | apartments, houses |
| `transactions/TG.csv` (UTF-16) | Apartment deals | apartments |
| `transactions/tg_darijumi_01012016-31102026.csv` + `tg_koordinatas_…` | Apartment deals and coordinates | apartments (history), backtest |
| `transactions/zvb_darijumi_01012016-31102026.csv` + `zvb_koordinatas_…` | Deals of land with buildings (one row per building) | houses |
| `transactions/zv_darijumi_01012016-31102016 (1).csv` + `zv_vertibu_zonas_un_koordinatas_…` | Land-only deals | land |
| `building.zip`, `cadastre/*.zip` | NĪVKIS XML; streamed by `cadastre_indexer.py` into `cadastre/cadastre.db` | building/cadastre lookups |
| `cadastre/agent_cadastre.db` | Compact extract of the same XML (buildings, parcels, premise groups, cadastral values, encumbrances) built by `ai-agent/tools/build_cadastre_db.py`; mounted read-only into `pacik-ai-agent` | PACIK AI Agent property profile |

Coordinates: in `aw_eka`, `KOORD_X` is the northing; in the tg/zvb files `KoordX` is the easting.
The house and land models use WGS84 (`DdN/DdE`, `DD_N/DD_E`). VZD publishes no coordinates for Rīga
houses, so they are placed by address.

The deal filters (whole shares, single objects, non-municipal sellers, price and area bounds) are
documented in VALUATION_MODEL.md.

## Refresh

**Deal files (automatic, weekly).** Cloud Scheduler job `pacik-data-refresh` (Mondays 04:00 Europe/Riga)
calls `POST /internal/data-refresh` (`address-api/data_refresh.py`). For the six CSVs of the VZD datasets
"Darījumi ar telpu grupām", "… ar zemes vienībām un būvēm" and "… ar zemes vienībām" (data.gov.lv,
monthly, CC BY 4.0) it:
1. finds the CSV resource by file-name prefix through the data.gov.lv CKAN API;
2. skips it when the URL and `last_modified` match `transactions/manifest.json`;
3. streams it to `transactions/<YYYY-MM-DD>/<file>`;
4. checks the required columns and that the row count is at least 97% of the previous version;
5. then points the manifest at the new file. A rejected file is deleted and an ERROR is logged.

The service reads the manifest at startup (log line "Data files: …"); new instances pick up new data.
First run 2026-12-06: all six files, identical to the manually uploaded ones (apartment deals 266,974
rows, house deals 354,044, land deals 206,386 before filtering). The old NĪTIS dataset (`TG.csv`) is only
a fallback if the manifest's apartment file cannot be read; VZD stops it at the end of 2026.

**Manual:**
1. Address register `aw_eka.csv` and `building.zip`: download from data.gov.lv, upload under the same
   names; for `building.zip` run
   `python address-api/build_buildings_db.py --zip building.zip --out buildings.db --compare <old>`
   and upload the result. The cadastre index (`pacik-cadastre-index` job) is no longer loaded by the service.
2. After a data change, run the backtests (`backtest.py`, `backtest_property.py`) and compare them with
   VALUATION_MODEL.md.

## Checked and not used

| Source | Decision | Why |
|---|---|---|
| cenubanka.lv (SIA City24) | No | The terms forbid scraping, commercial use needs a written agreement, and robots.txt disallows everything |
| kadastrs.lv portal | No scraping | The same VZD data is open on data.gov.lv (used); robots.txt blocks AI crawlers |
| ss.com | No | No API, and the terms restrict automated use. The owner decided (2026-12-06) not to request permission |
| tirgusdati.lv (SIA "Tirgus Dati") | Read from the owner's PC, owner's decision (2026-12-08) | Terms (13.08.2026) §5 forbid automated or mass collection without written permission; the owner decided not to ask and to read it "the same way as ss.com", accepting the risk. Only the public page `/vesture?q=<ss.com advert>` of adverts the agent analyses (tiers 1–5, not agencies), weekly, ≥20 s apart, never `/api/`; stops 6 h on 403/429. Kept: first-seen date, asking-price path (not deal prices). Internal use only, never resold or used in the B2B product (`extsources.py`) |
| kadastrakarte.lv (same company) | Read from the owner's PC, owner's decision (2026-12-08) | Terms (02.11.2026) §7 forbid scraping without written permission; same owner decision as tirgusdati.lv. Only the public building page `/ipasums/…/<building nr>` (server HTML), every 90 days per building; never `/api/`, `/data/` (robots.txt) or the advert archive (login). Kept: renovation year and the risk list (flood, noise, pollution, degraded buildings). Utility debts shown there are dropped on parse (seller's finances). Energy class and zoning load only from `/api/`, so they are not read. Internal use only |

Listing prices are not transaction prices, and a vanished listing does not mean a sale. If a listings
source is approved, store it as a separate data category (`market/…`). Never mix it into the
comparable sales.
