# PACIK.LV — API

Base URL: https://pacik-address-api-581028202745.europe-west1.run.app. CORS is open (`*`). The
responses are JSON, and error details are `{"detail": {"code": ..., "message": ...}}` with a Latvian
message.

## Public endpoints

| Method and path | Purpose | Rate limit per IP |
|---|---|---|
| `GET /` | The website | — |
| `GET /health`, `GET /api` | Status and loaded data counts | — |
| `GET /flats?building=` | Flats of a building (`object_code` from /search) in register order → `{"available": true, "flats": [{"code", "number", "area", "floor", "premises"}]}`; `available: false` when `flats.db` is missing | 60/min |
| `GET /search?q=` | Address autocomplete (min 3 characters) → `{"results": [{"address": ...}]}`. When a flat is typed ("40-13", "40 dz. 13", "40-"), the best building's matching flats come first with `flat_code`, `flat_number`, `building_address`, `area`, `floor` | 120/min |
| `GET /valuation` | Valuation (below) | 30/min |
| `POST /api/v1/leads/{submissionId}/sync` | Push a stored lead to Pipedrive | 10/min |

Over the limit: 429 `rate_limited`, with `Retry-After`.

### GET /valuation

| Parameter | Required | Notes |
|---|---|---|
| `q` | yes | Street and number, e.g. `Brīvības iela 100` |
| `city` | yes | Settlement or parish from the selected address, e.g. `Rīga`, `Vecates pag.` |
| `area` | yes | m²: apartment area, house area, or land area for `Zeme` |
| `property_type` | no | `Dzīvoklis` (default), `Privātmāja`, `Zeme` |
| `land_area` | no | Houses: parcel area in m² |
| `land_type` | for `Zeme` | `building`, `agricultural`, `forest`, `other` |
| `flat_code` | no | Apartments: flat address code from `/flats`. Picks the flat's register facts (area, floor) for `property_profile` instead of matching by area; ignored when it is not a flat of this building. The estimate itself does not change |

Every successful response includes these fields:
- `estimated_value`, `estimated_min`, `estimated_max`;
- `average_price_per_m2` (land also has `average_price_per_ha`);
- `comparable_count`, `confidence` (`high`/`medium`/`low`);
- `selection_method`;
- `comparables` (up to 10, with address, date, price, area and time factor).
- `market` (or null): `target` {lat, lon}; `comparables` map points {lat, lon, address, month, area, price_per_m2}, where `address` is the building only for apartments (no apartment number) and null for houses and land; `trend` {radius_m, points: [{year, median_price_per_m2, count}]} or null when fewer than 4 years have 5+ sales within 1, 2 or 5 km.

Error codes:

| HTTP | Code | Meaning |
|---|---|---|
| 404 | `address_not_found` | Houses and land only: the address is not in the register for that city |
| 422 | `insufficient_comparables` | Too few comparable sales nearby |
| 422 | `building_type_mismatch` | Apartments only: the address is not a residential building |
| 422 | `unsupported_property_type` | Commercial or other types |
| 422 | `land_type_required` | `Zeme` without `land_type` |
| 503 | — | Data not loaded yet |

### POST /api/v1/leads/{submissionId}/sync

`submissionId` is a Firestore document id (`[A-Za-z0-9]{10,40}`). No body. The response is
`{"status": ...}`:

| Status | Meaning |
|---|---|
| `synced` (with `priority`) | Lead created or updated in Pipedrive |
| `crm_disabled` | No Pipedrive token configured |
| `busy` | Another sync of this lead is running; retry later |
| `expired` | Submission older than 48 h and never synced |
| `not_found` (HTTP 404) | No such submission |
| `crm_error` (HTTP 502) | Pipedrive refused or was unreachable |

## Debug endpoints

`/sample`, `/transaction-sample`, `/transaction-columns`, `/transactions/search`,
`/building-sample`, `/building-info`, `/address-coordinate-debug`, `/address-debug`,
`/building-by-code`, `/building-by-address` and `/building-db-columns` return 404 unless the
service runs with `PACIK_DEBUG_ENDPOINTS=1`.
