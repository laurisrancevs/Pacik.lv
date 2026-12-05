# PACIK.LV production smoke tests

After Cloud Run deploy, run these public API checks:

1. /valuation?q=Purvciema%20iela%2020&area=50&city=Rīga
   - HTTP 200
   - selection_method = hierarchical_geo_similarity_v3
   - estimated_value > 0
   - comparable_count > 0
   - target_coordinates present

2. /valuation?q=Raņķa%20dambis%205&area=60&city=Rīga
   - HTTP 200
   - residential target building
   - estimated_value > 0
   - comparable_count > 0

3. /valuation?q=Purvciema%20iela%2038&area=50&city=Rīga
   - HTTP 422
   - code = building_type_mismatch

These are regression checks for valuation, geographic matching, and the non-residential safety guard.

## Māju un zemes modeļa pārbaude

`python -m unittest -v test_property_sales` palaiž API, datu atlases un atjaunošanas testus direktorijā `address-api`.
`python backtest_property_sales.py /path/to/property-sales.sqlite 2026-01-01` pārbauda modeli pret faktiskajām vēsturiskajām cenām. Katram darījumam salīdzinājumā izmanto tikai agrākus darījumus.

Māju un zemes aprēķins ir eksperimentāls. API to ielādē, ja Cloud Run ir iestatīts `PACIK_ENABLE_PROPERTY_SALES=1` un datu spainī ir `transactions/property-sales.sqlite`. GitHub periodiskais indeksa pārbūves darbs ir ieslēdzams ar repozitorija mainīgo `PACIK_PROPERTY_SALES_REFRESH=1`. Darbam vajag lasīšanas tiesības datu spainī un rakstīšanas tiesības prefiksā `transactions/`. Izvietotās API instances jauno indeksu ielādē startējot.

Pārbūve atlasa jaunākos spainī ievietotos VZD failus, sasaista tā paša perioda koordinātas un publicē indeksu tikai pēc abu darījumu failu veiksmīgas pārbaudes. Pirms pārbūves darbs pārbauda oficiālo VZD katalogu un ielādē spainī trūkstošos māju un zemes CSV failus. [Māju darījumu avots](https://data.gov.lv/dati/lv/dataset/darijumi-ar-zemes-vienibam-un-buvem) un [zemes darījumu avots](https://data.gov.lv/dati/lv/dataset/darijumi-ar-zemes-vienibam) ir pieejams ar CC BY 4.0 licenci.
