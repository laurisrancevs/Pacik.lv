# Changelog

## 2026-12-08
- PACIK AI Agent: owner's flat rules. 1st-floor and Soviet-series flats are excluded from alerts and AI. Pre-war and Stalin-era buildings get priority (new Lead Score criterion `era`). Flats reach Telegram only above 100 000 EUR with a Lead Score above 30.
- PACIK AI Agent: tirgusdati.lv advert history and kadastrakarte.lv building card read from the owner's PC (owner's decision; public pages only, slow, no /api/, utility debts dropped): earlier first-seen date and asking-price path feed the Lead Score and report, renovation year and building risks in the report and dashboard.
- PACIK AI Agent: property profile from VZD cadastre open data (building year/floors/area/walls, parcel area and land use, flat match, cadastral value, encumbrances), conservative/likely/optimistic value from deal quartiles, advert-vs-register Lead Score signal, Telegram stage-2 report with deals, risks, advantages, three call arguments and links to tirgusdati.lv / kadastrakarte.lv (no automated use of those sites: their terms forbid it).
- PACIK AI Agent: instant Telegram alerts now also for the rest of Riga (new tier 5: flats outside the centre, land); no AI follow-up unless the seller looks like the owner. Segments are recomputed once on start-up.
- PACIK AI Agent: dashboard tab "Monitorings" (PC status, feeds, today's numbers, review list of likely agents); owner/agent correction buttons on the lead card; locked service start-up (fixes a double migration on cold start); monthly cost estimate in PROGRESS.md.
- PACIK AI Agent: owner/agency filter — five seller classes with reasons, ss.com company block ("Uzņēmums", logo, WWW) read on the owner's PC as yes/no signals, learned agency names, photo watermarks via Gemini; agencies never reach Telegram, likely agents go to a review list (/parbaude).
- PACIK AI Agent: 24/7 ss.com monitor — priority segments (central Riga flats, Riga and Pierīga houses), feeds every 2 minutes, instant two-stage Telegram alerts with photo, Telegram commands (/new, /centrs, /majas, /hot, …), 08:00 plan and 20:00 summary, watchdog when the PC stops sending.
- PACIK AI Agent phase 3: full ss.com listing pages read from the owner's PC, Gemini photo/text analysis and Latvian call plans (cached, budget-capped), Lead Score v2 (owner's points table, editable weights), Telegram cards with outcome buttons, 7/14/30/60/90-day re-checks, outcome analytics with weight suggestions, "brokers don't call" → do not contact.
- PACIK AI Agent: PACIK.LV import every 15 minutes, instant Telegram alerts (sell soon / new HOT / price cut ≥5 %, quiet at night), ss.com read every 30 minutes from the owner's PC.
- PACIK AI Agent: Pipedrive drafts with duplicate check (own links, website sync, phone, address), approval in a new "CRM" tab, follow-up activity; test mode (no writes) deployed. Telegram morning plan at 07:00 (waiting for the bot token).
- PACIK AI Agent phase 1 MVP on branch `feature/pacik-ai-agent` (`ai-agent/`, separate service, not deployed): legal-source connectors, listing DB with dedup, price history and relisting, owner/agent classifier, PACIK valuation integration, explainable 0–100 seller score, dashboard and API. See PROGRESS.md.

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
