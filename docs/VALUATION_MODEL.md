# PACIK.LV — Valuation model

Last updated: 2026-12-05. Model id: `hierarchical_geo_recency_v13_time_adjusted`.
Apartments use the model below. Private houses (`house_comparables_v1`) and land (`land_comparables_v1`)
are described in "Houses and land". Commercial and other properties return 422 `unsupported_property_type`.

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
- City is taken from the deal, the same way the front end derives it from the selected address.

| Metric (all test sales) | v12 (before) | + building fix | v13 (+ time index) | **v13 + city match (live)** |
|---|---:|---:|---:|---:|
| Coverage (estimate given) | 78.5% | 94.3% | 94.3% | **99.0%** |
| Median absolute % error (MdAPE) | 21.3% | 21.4% | 18.0% | **18.1%** |
| Mean absolute error | 18,072 € | 18,166 € | 15,644 € | **15,153 €** |
| Median bias (estimate vs price) | −15.4% | −14.8% | −4.1% | **−4.2%** |
| Within ±10% | 27.1% | 27.4% | 31.7% | **31.3%** |
| Within ±20% | 47.2% | 47.0% | 53.8% | **53.6%** |
| Actual price inside shown range | 18.5% | 18.5% | 20.4%¹ | **49.2%** |

¹ v13 was run before the ranges were widened.

The city match fix makes the target address resolve in the requested city or parish. Before it,
the first "Rīgas iela 50" in any town was used, because that address exists in 29 settlements.

Results by segment (final column):

| Segment | Sales | MdAPE | Median bias | Within ±20% |
|---|---:|---:|---:|---:|
| Rīga | 1,217 | 16.9% | −2.2% | 56.3% |
| Outside Rīga | 783 | 20.2% | −7.4% | 49.3% |
| < 50k € | 982 | 20.7% | +4.3% | 48.6% |
| 50–100k € | 578 | 19.0% | −11.1% | 52.8% |
| 100–200k € | 342 | 11.3% | −6.9% | 67.4% |
| ≥ 200k € | 98 | 12.8% | −9.8% | 59.8% |
| Confidence: high | 1,162 | 14.7% | −3.3% | 61.2% |
| Confidence: medium | 547 | 21.6% | −7.2% | 46.6% |
| Confidence: low | 272 | 27.1% | −2.2% | 35.3% |

No estimate was given for 19 of the 2,000 sales: 10 had too few comparables and 9 were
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

1. Fixed 2026-12-05: the front end sends the settlement or parish from the selected address,
   and the API matches the target address within that city.
2. Fixed 2026-12-06: `buildings.db` is rebuilt by `build_buildings_db.py` from VZD `building.zip`. Each
   address code gets its main building: residential first, then the largest. Before, the last building
   was kept, often a shed. Of 456,541 address codes, 208,238 changed building and 156,052 became
   residential; none lost a residential building. Apartment backtest (2,000 sales, seed 42): coverage
   99.0% → 99.5%, MdAPE 18.1% → 18.2% (no change within noise). The sales-based fallback stays as a
   safety net.
3. Use the flat's condition, floor and rooms (the form already collects condition). Floor effect
   measured on the backtest: median signed error +0.1% on 1st floors, −4.7% in middle floors and
   −7.1% on top floors (buildings with 3+ floors). A floor adjustment would gain under
   1 pp MdAPE, so the form does not ask for the floor yet. Condition is not in the VZD data, so its
   effect cannot be calibrated from sales.
4. Calibrate on a separate window. Try a region-level index for large cities.
5. Rerun the backtest after each model change and update this file.
6. VZD says the old NĪTIS open dataset stays available only until the end of 2026. Move the
   refresh to the successor datasets on data.gov.lv ("Darījumi ar telpu grupām", "… ar zemes
   vienībām", "… ar zemes vienībām un būvēm"; check their licences, which should be CC BY 4.0
   with VZD attribution).

## Houses and land

Code: `address-api/property_models.py`. Backtest: `address-api/backtest_property.py`.

### Data

- Houses: VZD `zvb_darijumi_*` (land with buildings, one row per building) and `zvb_koordinatas_*`
  (WGS84 `DdN/DdE`). A sale is used when the deal holds exactly one house (use code 1110 or 1121),
  covers one whole parcel and the whole building, and the seller is not a municipality or the state.
  Ancillary buildings (sheds, garages) may be part of the deal. Price ≥ 3,000 EUR, house area 30–1,500 m²,
  and 40–8,000 EUR/m². VZD publishes no coordinates for Rīga houses, so they are placed by their
  address from `aw_eka.csv` (`DD_N/DD_E`). This leaves 41,931 sales.
- Land: VZD `zv_darijumi_*` and `zv_vertibu_zonas_un_koordinatas_*`. A sale is used when it is a
  single-row deal of one whole parcel with a non-state, non-municipal seller. Price ≥ 300 EUR,
  area ≥ 100 m², and 0.005–600 EUR/m². This leaves 127,534 sales. The land type comes from the main purpose
  code: 01 is agricultural, 02 forest, 06–10 building land, and anything else is "other".
- The target location is the WGS84 coordinate of the selected address. For houses, the building
  year and wear come from `buildings.db` when that building is residential.

### Method

1. Search rings: houses at 2, 5, 10, 20 and 40 km. Land rings depend on the type, from 1.5 to 60 km.
   A ring is used when it holds at least 5 earlier sales of the same segment that pass the size
   filters: house area ×0.6–1.6 (×0.45–2.2 in the last ring), land area ×0.33–3, and land parcels
   ×0.4–2.5.
2. Time adjustment: a quarterly median unit-price index per segment and region (Rīga or other),
   smoothed over 4 quarters and clamped to 0.6–2.0. Only sales before the valuation date are used.
3. Weights combine distance, recency and similarity (area; for houses also land area, year and wear).
   The 25 best-weighted sales are kept.
4. Size adjustment: unit prices fall with size. A local elasticity of unit price to area is fitted
   from the comparables, shrunk towards −0.3 and clamped to −0.9…0.1. Every comparable is then moved
   to the target's size.
5. The estimate is the weighted median unit price times the area.
6. Confidence is high with ≥ 10 comparables, an interquartile spread ≤ 0.6 of the median and a
   median distance ≤ 3 km. It is medium with ≥ 7 comparables and a spread ≤ 1.0, otherwise low.
   Forest land is always low, because the timber stock is not in the sales data.

Each range equals the median absolute error of its confidence level in the backtest:

| Confidence | Houses | Land |
|---|---:|---:|
| High | ±21% | ±27% |
| Medium | ±41% | ±34% |
| Low | ±49% | ±50% |

### Backtest (2026-12-05)

Test sales are 2,000 per type, drawn at random from 2025-11-01 to 2026-10-31 (seed 42). Only earlier sales are visible.

| Segment | Sales | Coverage | MdAPE | Median bias | Within ±20% |
|---|---:|---:|---:|---:|---:|
| Houses, all | 2,000 | 100% | 38.5% | +1.0% | 29.4% |
| Houses, Rīga | 130 | 100% | 26.8% | −3.3% | 40.0% |
| Houses, high confidence | 536 | 100% | 20.7% | +4.0% | 49.3% |
| Land, all | 2,000 | 99.9% | 39.6% | −1.6% | 28.2% |
| Land, building | 794 | 99.9% | 41.2% | +8.2% | 28.8% |
| Land, agricultural | 752 | 100% | 32.1% | −6.9% | 31.1% |
| Land, forest | 340 | 99.7% | 50.0% | −16.4% | 21.5% |
| Land, high confidence | 402 | 100% | 26.9% | +6.5% | 39.8% |

Houses and land are much less uniform than apartments. The VZD data does not describe condition,
finishing, utilities or timber, so errors are about twice the apartment errors. The site shows the wide
range and offers a specialist consultation. Ideas to improve accuracy:
- use the user's condition answer;
- match houses by wall material;
- use cadastral value zones;
- use the forest inventory (MVR) for forest land.
