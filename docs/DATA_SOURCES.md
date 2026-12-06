# PACIK.LV — Data sources

Last checked: 2026-12-06.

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

Coordinates: in `aw_eka`, `KOORD_X` is the northing; in the tg/zvb files `KoordX` is the easting.
The house and land models use WGS84 (`DdN/DdE`, `DD_N/DD_E`). VZD publishes no coordinates for Rīga
houses, so they are placed by address.

The deal filters (whole shares, single objects, non-municipal sellers, price and area bounds) are
documented in VALUATION_MODEL.md.

## Refresh (manual today)

1. Download the new files from data.gov.lv / VZD.
2. Upload them to the bucket under the same names.
3. For building or cadastre zips:
   - run `python address-api/build_buildings_db.py --zip building.zip --out buildings.db --compare <old>`
     and upload the result;
   - run the Cloud Run Job `pacik-cadastre-index`.
4. Restart the service by deploying a new revision.
5. Run the backtests (`backtest.py`, `backtest_property.py`) and compare them with VALUATION_MODEL.md.

**Deadline:** VZD keeps the old NĪTIS dataset only until the end of 2026. Switch to the successor
datasets:
- "Darījumi ar telpu grupām";
- "… ar zemes vienībām";
- "… ar zemes vienībām un būvēm".
Check their columns and licence first.

## Checked and not used

| Source | Decision | Why |
|---|---|---|
| cenubanka.lv (SIA City24) | No | The terms forbid scraping, commercial use needs a written agreement, and robots.txt disallows everything |
| kadastrs.lv portal | No scraping | The same VZD data is open on data.gov.lv (used); robots.txt blocks AI crawlers |
| ss.com | No | No API, and the terms restrict automated use. The owner decided (2026-12-06) not to request permission |

Listing prices are not transaction prices, and a vanished listing does not mean a sale. If a listings
source is approved, store it as a separate data category (`market/…`). Never mix it into the
comparable sales.
