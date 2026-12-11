# Changelog

## 2026-12-11
- House and land price pages for SEO: `/maju-cenas`, `/maju-cenas/<novads|city|riga/apkaime>`, `/zemes-cenas`, `/zemes-cenas/<...>` (`property_areas.py`, `property_area_pages.py`), built at startup from exactly the sales the house and land models use. Houses: 12-month median price and €/m², deals, change vs the previous 12 months, medians by house size and build year, €/m² by year. Land: medians per type (building €/m², agricultural and forest €/ha), building-land €/m² by year. Only places with at least 15 sales in 24 months (local test on the 2026-10 data: 39 house and 57 land pages, plus Rīga neighbourhood house pages in production). Linked from the home footer and the price-page nav, and listed in the sitemap.
- Sitemap: served with `no-store` until all price pages are loaded. The CDN had kept a cold-start copy with only 2 URLs for 24 hours. The cache was purged by re-releasing the same Firebase Hosting content, and the sitemap was resubmitted in Search Console.
- Telegram alert for every new website form (fresh submissions only), then again at WARM / HOT.
- Valuation flow v2 (owner's brief): 4 steps. 1) address + property-type cards (Dzīvoklis / Māja / Zeme) + "Sākt vērtēšanu" and a short trust line, in the hero; 2) property details with condition chips, "Aprēķināt vērtību"; 3) the valuation is calculated first, then "Tava īpašuma vērtējums ir sagatavots!" ticks only real results (address found, number of comparable sales, value calculated) with the price hidden (A) or a rough range (B), contact form (name and phone required, email optional), when we call, separate marketing consent, owner's photo and quote; 4) result (value, range bar, €/m² for flats, comparables, confidence, range factors, disclaimer), sale question as three cards right under the price, owner's consultation card. No automatic price → honest message and a "Pieprasīt bezmaksas vērtējumu" form.
- A/B test: `GET /api/v1/flow` returns the mode from the Cloud Run env `FLOW_VARIANT` (A / B / split, default A); the page picks a variant per visit (memory only, no cookie), `?v=a|b` previews one. The variant is stored on the lead (`flowVariant`, Firestore rules updated) and shown in the Pipedrive note; every analytics event carries `flow_variant`.
- Analytics events renamed to the brief: valuation_started, address_selected, property_details_completed, valuation_calculated, contact_form_viewed, lead_submitted, valuation_viewed, hot_lead, warm_lead, cold_lead, consultation_requested (consent.js maps lead_submitted and warm/hot_lead to the Ads conversions). appointment_booked / contract_signed / deal_closed happen in Pipedrive and need offline conversions (not built).
- Pipedrive: leads without a sale answer are titled "[NEKLASIFICĒTS] …" until they answer.
- Measurement: cookie consent banner (`/consent.js`, equal "Piekrītu"/"Noraidīt", choice in localStorage, "Sīkdatņu iestatījumi" link in footers). Only after consent it loads Google Analytics 4 (`G-XPPV7PMFTT`, property in the `pacik-lv` Firebase account) and sends events without personal data: `step_view`, `generate_lead`, `valuation_shown`, `sale_intent` (cold/warm/hot), `consultation_request`. Google Ads id and lead conversion label are empty placeholders in `consent.js` until the Ads account exists. Privacy policy: new section 6.1 Sīkdatnes and Google as a recipient.
- Apartment price pages for SEO: `/dzivoklu-cenas` (index) and `/dzivoklu-cenas/riga/<apkaime>` or `/dzivoklu-cenas/<town>`, built at startup from the eligible VZD apartment sales (`areas.py`, `area_pages.py`): 12-month median €/m² and price, deal count, change vs the previous 12 months, medians by size band and building era (24 months), €/m² by year. Only areas with at least 15 sales in 24 months get a page (44 Rīga neighbourhoods, 82 towns on the 2026-10 data). Rīga neighbourhood boundaries from data.gov.lv `rigas_apkaimes` (CC BY 4.0) in `address-api/data/riga_apkaimes.json`. Pages are in the sitemap and linked from the home page nav and footer.
- Google Search Console: property `https://pacik.lv/` verified with the `google-site-verification` meta tag in `index.html` (keep it); `/sitemap.xml` submitted, indexing of the home page requested.
- SEO: page title with search words ("Dzīvokļa, mājas un zemes vērtība bez maksas | PACIK.LV"); one h1 (the result number is a styled div); four more FAQ answers (how the value is computed, market vs cadastral value, houses and land, not for banks or courts); JSON-LD graph with WebSite, Organization, WebApplication and FAQPage; sitemap lastmod; `/flats` disallowed in robots.txt. Root `index.html` synced with `address-api/index.html` again (the CI copy check).

## 2026-12-10
- Flat numbers in the address box: typing a flat ("Brīvības iela 40-13", "40 dz. 13", "40-") lists that building's flats first (with register area and floor); picking a building lists its flats right away. A picked flat fills in step 2 (type Dzīvoklis, flat, area). `/search` results for flats carry `flat_code`, `flat_number`, `building_address`, `area`, `floor`.
- Flat numbers: after an apartment address is picked, the form lists the building's flats from the VZD address register (number, register area, floor) with a "Mana dzīvokļa nav sarakstā" option; a picked flat fills in the area (editable), and the result page shows that flat's register facts. Without a list, a free-text flat number field. The flat number is stored as `flatNumber` and shown in the Pipedrive lead address ("Brīvības iela 40 - 12, Rīga"). New `GET /flats`, `flat_code` on `/valuation`, `flats.db` built by `build_flats_db.py`. Firestore rules allow the optional `flatNumber`.

## 2026-12-09
- Cloud Scheduler `pacik-site-warmup` pings `/health` every 5 minutes so the first visitor after a quiet period does not wait for a cold start.
- Address autocomplete: a town typed after an address that does not exist there ("Meža iela 3, Ādaži") still lifts that town's addresses (Garciems, Ādažu nov.) above Rīga.
- `/robots.txt` and `/sitemap.xml` for search engines (API paths excluded).

## 2026-12-08
- Result page: "Par īpašumu reģistrā" block with VZD cadastre facts (building year, floors, walls, flats; flat if identified by area; land area and use; cadastral value marked as not a market value; heritage/flood and other restrictions in short Latvian; differences from the entered area). The calibrated range ends are labelled Konservatīvā / Optimistiskā. Same cadastre profile as the PACIK AI Agent (`property_profile.py`).
- Address autocomplete with numbers: a flat number ("95-23", "dz. 5") is dropped because the register lists buildings; when nothing matches, trailing words are dropped so the nearest addresses still show; the exact house comes before longer numbers and blocks (12 before 120, 55 before 55 k-2). The page ignores late answers to older keystrokes, waits 150 ms while typing and says when no address is found.
- Address autocomplete: matches word starts instead of any substring ("Miera" no longer lists farmsteads in "Valmieras nov."), ignores diacritics ("brivibas" finds "Brīvības"), ranks street addresses and Rīga first with house numbers in natural order. New `address_search.py`, a sorted index built at startup (~3 s, ~100 MB); typical query 1–10 ms.
- The suggestion list no longer hides behind the data-facts band below the search box.

## 2026-12-06
- Privacy policy and site footer: contact e-mail changed to infoparcik@gmail.com (controller stays "Lauris, PACIK.LV uzturētājs").
- "Piesakies konsultācijai" now opens a short contacts-only form (name, phone, e-mail, privacy consent). It is stored as a `submissions` document with `kind: "consultation"` (new Firestore rule shape) and synced to Pipedrive as a WARM lead "Konsultācija, <name>" with a call activity and no valuation.
- Weekly automatic refresh of the VZD deal files (Cloud Scheduler `pacik-data-refresh`, manifest in the bucket). Cold start ~45 s: the 8.6 GB cadastre DB is no longer loaded; service resized to 2 vCPU / 6 GiB, timeout 900 s. CORS limited to the site's origins; security headers.
- Fixed: "Piesakies konsultācijai" showed an empty thank-you view. It now starts the normal flow and records the consultation request automatically. Inline address error instead of a pop-up, Enter submits the address, Escape closes the form. Apartment valuation of an address not in the VZD register now says "address not found".
- Site published at https://pacik.lv (Firebase Hosting → Cloud Run); www.pacik.lv redirects there once its DNS record exists. Canonical, Open Graph and JSON-LD URLs use pacik.lv. Privacy policy: removed the "we do not sell data" line.
- Monthly lead retention job (24 months after last contact, Firestore + unconverted Pipedrive leads), Cloud Scheduler with OIDC. INFO logs now reach Cloud Logging.
- Privacy policy published at `/privatums` (controller: Lauris, infokeypointrealty@gmail.com), linked from the consent checkbox and the footer. Consent version 2026-12-06. Not yet reviewed by a lawyer.
- Result page: the central value shown large with a min–max bar, a map of the comparable sales (Leaflet + OpenStreetMap tiles) and a local price trend chart. Home page: a band with data facts. Share preview image (`/pacik-share.jpg`) and canonical / Open Graph tags.
- Result page explains in small print why the value range is wide, with factors per property type.
- Building table rebuilt: each address gets its main building (residential first, then the largest)
  instead of a shed. 156k addresses now resolve to a residential building.
- Final thank-you view after the sale question / consultation request; rounded price ranges.
- Leads moved to the EU Firestore database `pacik-eu` (europe-west1); all existing documents copied
  and verified. The site and the CRM sync use it. The US copy was deleted with the owner's approval,
  and the old database is locked.
- Pipedrive lead sync (`POST /api/v1/leads/{id}/sync`): person dedupe by phone, HOT/WARM/COLD,
  notes, follow-up call activity. Verified end to end with the owner's test lead.
- Deploy triggers anchored to `^main$`. Budget alert at 50 EUR per month.
- Docs: README, ARCHITECTURE, API, DATA_SOURCES, DEPLOYMENT, SECURITY, ROADMAP, CRM. Draft of the
  privacy policy.

## 2026-12-05
- House and land valuation (`house_comparables_v1`, `land_comparables_v1`), with form fields and
  Firestore rules for `landArea`/`landType`.
- Apartment model v13:
  - time-adjusted comparables;
  - ancillary-building fallback;
  - city-aware address matching;
  - calibrated ranges.
- 3-step form with privacy and marketing consents, the exact sale question, and a consultation request.
- SEO metadata, WebP hero image, per-IP rate limits, hidden debug endpoints, unit tests in CI.
- Fixed: the Firestore rule had rejected all leads since 2026-10-15.
