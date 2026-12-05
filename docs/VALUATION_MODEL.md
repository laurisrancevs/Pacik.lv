# PACIK.LV — Valuation model

Last updated: 2026-12-05. Model id: `hierarchical_geo_recency_v13_time_adjusted`.
Only apartments are supported. Houses, land and commercial properties return 422 `unsupported_property_type`.

## Data

- Sales: VZD `tg_darijumi_01012016-31102026.csv` (apartment deals from 2016-01-01 to 2026-10-31).
  Eligible deals: `ObjType = Dz`, one row per `DeaId` (no bundled multi-object deals),
  `FlatCount = 1`, and a whole-unit share (`PregShareParts = PregNrOfShares = 1`). This leaves 231,420 deals.
  A comparable must have a price/m² between 300 and 10,000 EUR.
- Addresses and coordinates: VZD `aw_eka.csv` (LKS-92 `KOORD_X/Y`, distances are Euclidean metres).
- Building attributes: `buildings.db`, which holds one building per address code.

## Method

1. **Target building.** The address is resolved to its VARIS code and building. If that building is
   non-residential, the address is still accepted when VZD has registered apartment sales at it.
   In that case the year and material come from the latest such sale. This covers addresses where
   the stored building is a shed, garage or cellar on the same parcel. Otherwise the request is
   refused with `building_type_mismatch` (for example, schools).
2. **Comparables, in tiers.** The model first takes sales in the same building. If there are too
   few, it adds sales on the same street with the same wall material and a building year within
   ±5 years, then within ±20 years. If there are still too few, it searches outward by distance:
   500 m, 1 km, 2 km, 3 km and finally 5 km. Each wider ring allows a larger age, area and
   material difference and gets a lower weight.
3. **Time adjustment (new in v13).** Each comparable's price/m² is multiplied by
   `index(reference) / index(sale quarter)`.
   - The index is the median price/m² of eligible sales per region (Rīga, rest of Latvia) and
     calendar quarter. Quarters with fewer than 30 sales are skipped.
   - The reference level is the mean of the two most recent complete quarters before the valuation
     date's quarter, so the index never uses future data.
   - The factor is clamped to 0.6–2.0. Sales inside the reference window are not adjusted.
4. **Outlier trimming and estimate.**
   - Comparables more than ±35% from the median price/m² are dropped, as long as at least 3 remain.
     At most 20 comparables are kept.
   - Each comparable is weighted by similarity (area, building age, distance), recency and the
     same-building bonus. The estimate is the weighted mean price/m² times the area.
   - Cached SS.COM asking prices may adjust the estimate by at most ±8%. This layer is currently
     empty.
5. **Confidence and range.** Confidence (high, medium or low) comes from the number of comparables,
   the number of same-building sales, average similarity and whether broad fallback rings were used.
   The range is ±15% (high), ±20% (medium) or ±30% (low). These are the backtest's median absolute
   errors, so about half of actual prices fall inside the shown range.

At least 3 comparables are required. Otherwise the API returns 404 `insufficient_comparables`.

## Accuracy (backtest)

Tool: `address-api/backtest.py`. It runs the production `valuation()` function.

**Setup**
- Test set: 2,000 randomly sampled sales (seed 42) registered from 2025-11-01 to 2026-10-31.
  Of the 21,965 eligible sales in that window, 4,408 with a price/m² outside 300–10,000 EUR
  were excluded.
- No leakage: for each test sale only deals registered strictly before its date are visible, and
  "today" is set to the sale date.
- City is taken from the deal (see the known issue below).

| Metric (all test sales) | v12 (production before) | + building fix | **v13** |
|---|---:|---:|---:|
| Coverage (estimate given) | 78.5% | 94.3% | **94.3%** |
| Median absolute % error (MdAPE) | 21.3% | 21.4% | **18.0%** |
| Mean absolute error | 18,072 € | 18,166 € | **15,644 €** |
| Median bias (estimate vs price) | −15.4% | −14.8% | **−4.1%** |
| Within ±10% | 27.1% | 27.4% | **31.7%** |
| Within ±20% | 47.2% | 47.0% | **53.8%** |

v13 results by segment:

| Segment | Sales | MdAPE | Median bias | Within ±20% |
|---|---:|---:|---:|---:|
| Rīga | 1,217 | 16.9% | −2.1% | 56.3% |
| Outside Rīga | 783 | 20.2% | −7.5% | 49.3% |
| < 50k € | 982 | 20.6% | +4.5% | 48.6% |
| 50–100k € | 578 | 18.7% | −10.8% | 53.1% |
| 100–200k € | 342 | 11.3% | −6.3% | 67.5% |
| ≥ 200k € | 98 | 14.1% | −7.9% | 58.7% |
| Confidence: high | 1,130 | 15.0% | −3.3% | 61.0% |
| Confidence: medium | 533 | 21.4% | −6.6% | 46.9% |
| Confidence: low | 223 | 29.5% | −0.7% | 33.6% |

No estimate was given for 114 of the 2,000 sales: 99 had too few comparables and 15 were
`building_type_mismatch`.

### Interpretation and limits

- Errors are measured against registered prices, which include non-market deals (between
  relatives, discounted sales). There is no field in the data that identifies them, so part of
  the error is not model error.
- The model knows nothing about a flat's condition, floor or renovation. This is the largest
  remaining source of error for individual flats.
- The range calibration used the same test window as the accuracy numbers. Re-check it on a later
  window.

## Known issues and next steps

1. The front end always sends `city=Rīga`, so outside Rīga only comparables whose address
   contains "rīga" are found. Send the real settlement from the selected address instead.
2. Fix `buildings.db` at the source: keep the residential building when an address has several,
   instead of relying on the sales-based fallback.
3. Use the flat's condition, floor and rooms (the form already collects condition).
4. Calibrate on a separate window. Try a region-level index for large cities.
5. Rerun the backtest after each model change and update this file.
