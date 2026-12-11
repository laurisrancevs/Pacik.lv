# PACIK AI Agent — progress

Branch: `feature/pacik-ai-agent`. Code: `ai-agent/` (see `ai-agent/README.md`). Website status: `docs/PROJECT_STATUS.md`.

## 2026-12-08 — Phase 1 MVP

### Audit (verified)

- Live API `pacik-address-api` answers `/health`. It has 611,071 addresses and 231,420 apartment deals.
- The `/valuation` endpoint works for apartments (Brīvības iela 100, Rīga: 81,216 €) and houses (Stacijas iela 33, Ikšķile: 144,000 €, 25 deals).
- Branch `feature/pacik-ai-agent` had a 109-line prototype: `scoring.py`, `import_listings.py`, `test_scoring.py`. The new package `ai-agent/pacik_agent` replaces it. Its rules (owner > agent, price drop, dedup by source id, contact off by default, invalid price rejected) are kept and covered by the new tests.
- Branch `pacik-ai-agent-mvp` has a 55-line FastAPI stub that reads a CSV from Cloud Storage. It is superseded and was not merged.
- No legal listing feed is available today. The owner ruled out ss.com. Facebook and City24 forbid automated collection. The only real sources are the PACIK.LV leads (Firestore) and authorised CSV exports.

### Done

- Modular source connectors, each with a stated legal status. CSV export and PACIK.LV submissions are connected. SS.COM, Facebook, City24, Pipedrive and manual entry are listed as not connected, with the reason.
- SQLite store with `tenant_id` on every table. It is mirrored to Cloud Storage for Cloud Run.
- Deduplication links listings across sources by normalised address + area ±3% + rooms + floor. Different flats in one building stay separate.
- Price history, price cuts, days on market and relisting detection. A removed listing is never treated as sold.
- Owner vs agent classifier with confidence and evidence. It uses: phrases (negations such as "aģentus lūdzu netraucēt" handled), the source's declared type, and one phone number appearing in many listings.
- Urgency phrases. Sensitive words (divorce, death, illness, debt, inheritance, auction) are deliberately ignored.
- PACIK valuation integration with address resolution against the VZD register. It reports "address not found" or "too few deals" honestly, and caches results for 30 days.
- Explainable 0–100 score, HOT/WARM/COLD, next action and commission (3% assumed).
- Recording call outcomes changes the score and is written to the audit log.
- Dashboard in Latvian:
  - sections: overview, priority, new, price cuts, all, sources and import;
  - property card with score reasons, valuation, comparables, price history, duplicates and contact (only if allowed);
  - DEMO marking, mobile layout.
- API protected by a bearer token. It fails closed in production without a token. It sets security headers and noindex.
- Dockerfile and a deploy recipe in `ai-agent/README.md`.
- CI runs the agent tests.

### Tests run

- `ai-agent/tests/test_agent.py`: 32 passed (GitHub Actions green as well) (unit, pipeline, scoring, sources with a fake Firestore, API with the token).
- Live: the demo CSV was imported against the real PACIK valuation API. Results:
  - The apartment and house got values.
  - The made-up land address correctly returned "address not found".
- Browser check of the dashboard at desktop and 375 px width:
  - The card opens.
  - Recording a call outcome rescored the lead (80 → 90).
  - No console errors.

### Deployed 2026-12-08 (verified)

- Cloud Run `pacik-ai-agent`, revision `pacik-ai-agent-00002-rdj`. Details in `ai-agent/README.md`.
- New private bucket `gs://pacik-lv-ai-agent-private` and secret `agent-api-token`.
- The existing service account `id-pacik-ai-agent` was given least-privilege roles.
- The Cloud Build service account got `objectViewer` on `run-sources-pacik-lv-europe-west1`, which `--source` deploys need.
- Access checks:
  - no Google login → 403;
  - login without the key → 401;
  - login with the key → 200;
  - the same through `gcloud run services proxy`.
- Real PACIK.LV leads imported:
  - 14 submissions → 8 properties (6 repeat submissions linked);
  - priority: 1 HOT (owner said "sell soon"), 7 COLD;
  - valuations: 5 valued, 1 address not found, 1 too few deals, 1 non-residential building.
- After the redeploy the data was reloaded from Cloud Storage, so persistence works.

### Retention added 2026-12-08

- `pacik_agent/retention.py` and the monthly Cloud Scheduler job `pacik-agent-retention` (1st of the month, 03:30 Riga).
- It deletes data after 24 months without activity, and deletes leads the website has already deleted.
- Clients (outcome "signed") are kept. If Firestore cannot be read, nothing is deleted.
- Tests: 36 passed.

### SS.COM connector 2026-12-08

- The owner reversed the 12-06 decision: the agent must analyse ss.com.
- Checked: the rules (in force 11.07.2026) forbid obtaining user data, but say nothing on reading listings. robots.txt allows listing pages and the RSS feeds.
- Built `pacik_agent/sscom.py`. It reads listing facts from 8 RSS feeds and collects no phones, names or photos. It also tries the street type when matching addresses to VZD, and throttles valuation calls.
- Fixed "225,000" price parsing.
- Tests: 41 passed.
- Live check from the office PC: 160 listings parsed, none missing price, area or address. Seller type was recognised for 23 of 160 (RSS has only the opening words).
- **From Cloud Run, ss.com times out on every feed.** It blocks data-centre traffic. The hourly job `pacik-agent-sscom` is created but paused. We do not route around the block. Owner decision needed on the access route.
- The owner chose to run the reading from his own computer, knowing ss.com may see it as working around the block. Setup:
  - `tools/sscom_uploader.py` in `%LOCALAPPDATA%\PACIK`;
  - Windows task "PACIK ss.com lasitajs", every 30 minutes since 2026-12-08 (was hourly);
  - endpoint `/api/v1/import/sscom-feeds`.
  The task runs only while the PC is on and the owner is logged in.
- First real runs (2026-12-08):
  - 160 listings created, 165 properties after the second run.
  - Valued: 38 apartments, 33 houses, 8 land plots.
  - Address not in the VZD register: 52 (many new-build projects and plots without a house number).
  - Land purpose not stated in the text: 13. Agent listings, which are not valued: 16.
  - All COLD on day one. Scores rise with days on market, price cuts and relisting as the hourly history builds up.
- Land purpose is inferred from the text only when it is explicit.
- A valuation is redone when its inputs change.
- Tests: 44 passed.

### Not done / open

- The PACIK.LV import runs only on demand (button or API), not on a schedule.
- Commission rate: the owner should confirm it (3% assumed).
- No real listing feed. The system needs a legal source, such as a partner agreement or a portal API.

### Technical decisions

- SQLite + Cloud Storage instead of Cloud SQL. This costs 0 € for one user. The `tenant_id` columns make the later move to PostgreSQL a storage swap.
- Phase 1 uses rules, not an LLM. Every point is explainable and testable. Gemini comes in phase 2 for text, and only next to the rules.
- The agent calls the existing `/valuation` endpoint, so there is one valuation model.
- Separate Cloud Run service. The public site is untouched.

## 2026-12-08 — Phase 2: Telegram morning plan

- `pacik_agent/daily_plan.py` builds the plan from the agent's own data. Its sections:
  - new leads (24 h);
  - the top 20–50 priority leads, or an honest note when there are too few;
  - price cuts (7 days);
  - callbacks;
  - unprocessed PACIK.LV leads;
  - total potential commission;
  - a rule-based strategy.
- Latvian number agreement is handled. Messages are split under the Telegram limit.
- No names, phones or e-mails go to Telegram.
- `pacik_agent/telegram.py`: Bot API sender. The chat is linked with a one-time code and getUpdates. The token is read from Secret Manager `telegram-bot-token`, which was created empty; the agent's service account can read it.
- Dashboard tab "Rīta plāns" shows a preview, plus link, unlink and send-now buttons.
- Cloud Scheduler `pacik-agent-daily-plan` runs at 07:00 Riga.
- Tests: 49 passed.
- The live preview on real data was checked.
- 2026-12-08: the owner created the bot and stored its token himself (the token was rotated after it was pasted in chat). Chat linked, test plan sent (`sent: 1`). The 07:00 job is enabled.

## 2026-12-08 — Phase 2: Pipedrive (test mode)

- `pacik_agent/crm.py`: duplicate check, drafts, approval, follow-up activity. Same conventions as the website sync. Details are in `ai-agent/README.md`.
- Nothing reaches Pipedrive without the agent's "Apstiprināt" on that exact draft. `AGENT_CRM_MODE=test` (default, deployed) reads the real CRM and simulates writes.
- Dashboard: a Pipedrive block in the property card (CRM status, contact entry for ss.com listings, "Sagatavot CRM ierakstu") and a new "CRM" tab with drafts, approve/reject and history.
- Morning plan: drafts waiting for approval, and HOT/WARM leads with no call outcome for 3+ days.
- Retention also deletes the CRM drafts and links of deleted leads.
- Agent service account got secretAccessor on `pipedrive-api-token`. Deployed revision `pacik-ai-agent-00014-8n8`.
- Verified live, read-only:
  - `/api/v1/crm/status` → mode test, token configured;
  - 3 PACIK.LV leads were recognised as already in Pipedrive through the website sync;
  - 2 ss.com properties were checked against real Pipedrive person/lead search with no match.

  Nothing was written to Pipedrive.
- Local dashboard check on DEMO data: contact → draft → approve (test) → history.
- Tests: 59 passed (Pipedrive faked; live mode tested against the fake: person, lead, note and activity, in that order, and only once).
- **Waiting for the owner:** try a draft in test mode, then say whether to switch to live mode.

## 2026-12-08 — Phase 2: continuous monitoring (owner: "dari visus 3 punktus, ss.com ik pēc 30 minūtēm")

- PACIK.LV import every 15 minutes: Cloud Scheduler `pacik-agent-pacik-import` → `/internal/import/pacik-submissions`. A change marker (newest submission and lead event) skips the full Firestore scan when nothing is new. Verified live: the first run imported 14 updates; the second run skipped in 0.17 s.
- Instant Telegram alerts (`pacik_agent/alerts.py`): "wants to sell soon" PACIK.LV owners, new HOT leads, ≥5 % price cuts on WARM/HOT. Each is sent once, quiet 22:00–08:00. The first run marks only. Verified live: the first run marked 1 event and sent nothing (by design).
- ss.com PC task: every 30 minutes, also on battery.
- **Found and fixed:** the PC task had been failing since install (result code 2). The script copy in `%LOCALAPPDATA%\PACIK` was written from Claude's sandbox and is not visible to Windows Task Scheduler; the earlier successful log lines were manual test runs. The owner copies the script once from the repo (command in the report). Until then ss.com is read only by hand.
- Cost: one more Cloud Scheduler job (about 0.10 USD/month). The rest stays in free tiers.
- Deployed revision `pacik-ai-agent-00015-4gj`. Tests: 63 passed.

## 2026-12-08 — Phase 3: deeper seller finding (owner's spec "padziļināta pārdevēju atrašanas algoritma izstrāde")

Done (details in `ai-agent/README.md`, "Listing enrichment and Lead Score v2"):

- **Page reader.** Reads full ss.com pages from the owner's PC. Re-checks at 7/14/30/60/90 days. Records removal, description and photo changes as confirmed events. A slug and area check protects against ss.com's redirect to other adverts.
- **Text check (rules).** Quality, missing info, urgency phrases. "Mākleriem nezvanīt" sets do_not_contact.
- **Gemini analysis.** Flash-Lite scores photos and text, 0–100. 3.8 Flash writes a Latvian call plan for listings scoring ≥ 60. Results are cached and budget capped.
- **Lead Score v2.** Uses the owner's points table and bands. Missing data is not counted against a listing. Confidence is shown separately. Weights are editable.
- **Telegram.** Cards with 6 buttons, polled each minute 07–22 (`pacik-agent-telegram-poll`).
- **Learning from calls.** "Analītika" tab with weight suggestions after 30 outcomes.
- **Granted** `roles/aiplatform.user` to `id-pacik-ai-agent@`. **Deployed** revision `pacik-ai-agent-00016-pgw`.

Decisions:

- **No BigQuery.** The data is < 1 MB. SQLite + GCS is enough, and BigQuery would add cost and maintenance without a need.
- **Credits.** Whether the promo credits (expire 2026-12-16) cover Vertex AI could not be verified from the CLI. The owner can see it in Billing → Credits.
- **ss.com from the PC only.** ss.com blocks Cloud Run, and that block is not bypassed.

Tests: 76 passed.

## 2026-12-08 — Phase 3b: 24/7 ss.com monitor (owner's spec "prioritārais 24/7 SS.COM monitorings")

Test of the enrichment on real adverts (before this step):

- **Volume:** 59 pages read, 63 Gemini analyses.
- **Cost:** 0.27 USD in total, about 0.43 cents an analysis.
- **Quality:** checked by hand. The analyses are specific and in correct Latvian. They give photo issues, missing information and grammar errors, and quote motivation only word for word.
- **Bug found:** two requests saved the DB at once (412) and one page was lost. Fixed with a lock, and a page left without analysis is now queued again.
- **Finding:** scores were mostly "zema" and no call plan was made at threshold 60. The plan threshold is now 50.

Done in this step:

- Priority segments, faster feeds (2/10 min) with gap detection.
- Two-stage Telegram alerts with photo, silent at night, /pause.
- 12 commands.
- Morning plan at 08:00 and 20:00 summary.
- Watchdog.
- AI limited to the priority segments.
- Deployed revision `pacik-ai-agent-00018-tpp`. Scheduler: poll every minute 24/7; `pacik-agent-evening` at 20:00; daily plan at 08:00. Windows task every 10 minutes.

Tests: 87 passed.

Not possible without the owner:

- ss.com does not answer Google Cloud, so the monitor runs only while the PC is on. The choice is the owner's: keep the PC on, use a small always-on device at home, or ask SS for permission or a data feed.
- The new uploader must be copied once by the owner (Windows cannot see files written from Claude's sandbox).

## 2026-12-08 — Phase 3c: owner/agency filter (owner's spec "automātiska mākleru un aģentūru filtrēšana")

ss.com HTML studied with a digit-masked probe on 12 adverts. The seller block (`div#tr_cont` → `table.contacts_table`) has rows labelled in `td.ads_contacts_name`:

- "Uzņēmums:" — the company name;
- "WWW:" — a `/go/` redirect link;
- "PDF:" — a catalogue;
- a company logo `i.ss.com/images/logo/…`;
- a broker's photo `i.ss.com/images/profile/…`.

Built (details in `ai-agent/README.md`, "Owner or agency"):

- The PC reduces this block to yes/no signals plus the company name, then deletes it.
- Five classes, each with its reasons.
- Learned agency names; Gemini watermark check.
- Agencies never reach Telegram; likely agents go to the review list `/parbaude`.
- Silent correction when an announced advert turns out to be an agency's.
- Manual override.

Test on real adverts: 160 pages read with the new reader (no errors), plus RSS-only adverts.

| Class | First run | After rules fix |
|---|---:|---:|
| AGENT_CONFIRMED (all from ss.com's own company row/logo, i.e. certain) | 56 | 56 |
| AGENT_LIKELY | 100 | 74 |
| OWNER_CONFIRMED | 13 | 13 |
| OWNER_LIKELY | 71 | 79 |
| UNKNOWN (page not yet read) | 55 | 82 |

Accuracy, checked by hand (no labelled ground truth exists):

- **Text rules.** 59 adverts were "agent" on text alone. Most were false alarms ("ekskluzīva" as a quality word, "bez bankas starpniecības", a lone "SIA"). The rules were split into strong broker words, developer signs and weak words (weak words count only in pairs). Result: 8 text-only, plus 25 "developer / project".
- **Owners.** Of 22 adverts read as owner/owner-likely, about 17–18 read clearly as the owner's own text. About 4 read very professionally and may be brokers without a company profile on ss.com, which nothing on the page can prove. So "owner" ≈ 80 % right by reading, not verified.

Revision `pacik-ai-agent-00020-4vz`. Tests: 92 passed.

**Owner action needed:** copy the new `sscom_uploader.py` to `%LOCALAPPDATA%\PACIK`. The old copy sends pages without the company signals, so its adverts stay UNKNOWN (announced with a warning) instead of being filtered.

## 2026-12-08 — Phase 3d: dashboard for the monitor and filter

- Lead card shows the seller class with its reasons and two buttons, "Īpašnieks" / "Mākleris", to correct the filter (manual class always wins; `POST /api/v1/leads/{id}/seller`).
- New tab "Monitorings": whether the PC is sending, today's new adverts by segment and seller class, alerts, pages, AI cost, per-feed read times and gaps, and the "iespējams mākleris" review list.
- Fix: two first requests after a cold start could open and migrate the database twice ("duplicate column"); service start-up is now locked.

Monthly running cost after the promo credits end (2026-12-16), estimate:

| Item | Assumption | USD / month |
|---|---|---:|
| Gemini (Vertex AI) | today 82 analyses = $0.38; caps 80 analyses + 25 call plans a day, hard cap | 12–18 (max 25) |
| Cloud Run `pacik-ai-agent` | ~70k short requests (Telegram poll every minute, PC uploads every 2 min, imports); request-based billing, min 0 instances; free tier shared with the website service | 0–5 |
| Cloud Scheduler | 6 jobs, 3 free | 0.30 |
| Cloud Storage | small DB file, ~60k writes | < 1 |
| **Total** | | **≈ 13–25, max ~30** |

Not measured from billing data yet; check the first full month in the billing console.

Revision `pacik-ai-agent-00021-dcd`. Tests: 92 passed. Checked live: /health, /api/v1/monitor/status, /api/v1/sellers/review return 200; dashboard tab and card buttons checked in the local preview.

## 2026-12-08 — Alerts for the rest of Riga (owner: "Jā" to instant alerts for all of Riga)

- New tier 5 "Rīga — <district> (dzīvoklis/zeme)"; "other" moved to tier 6. Tier 5 is announced instantly; AI (and the stage-2 reply) only for owner-looking sellers, so the AI cap is unchanged. Expected ~50 more alerts a day (51 such adverts on 2026-12-08).
- Tests: 93 passed.

## 2026-12-08 — Phase 4: property profile and report (owner's spec "papildu datu avotu integrācija")

**Legal check first.**
- tirgusdati.lv (terms of 13.08.2026, §5) and kadastrakarte.lv (terms of 02.11.2026, §7) belong to the same company, SIA "Tirgus Dati".
- Both forbid automated or mass collection without written permission. kadastrakarte.lv also forbids systematic copying of its advert archive.
- So: no automated use. The agent links to both sites for a manual look. A written-permission request is drafted for the owner to send; the agent does not send it.

**Built instead, from the primary sources** (both sites themselves aggregate VZD, BIS, TAPIS and similar registers):
- **`tools/build_cadastre_db.py`** turns VZD cadastre open data into `gs://pacik-lv-address-data/cadastre/agent_cadastre.db`, 2.3 GB, built in ~7 min with streaming XML parsing:
  - 1,611,084 buildings;
  - 1,055,357 parcels;
  - 2,114,324 premise groups;
  - 12.3 M cadastral values (universal and fiscal);
  - 4,793,884 encumbrances.

  The file is mounted read-only in Cloud Run, and lookups are indexed (< 10 ms locally).
- **`cadastre.py`** builds the profile: building, parcel, flat (only on a unique floor and area match), cadastral value (never the building's value for an unidentified flat), risks (cultural monument/UNESCO and flood for all; servitudes, waterside, high voltage, railway and nature protection for houses and land), and advert-vs-register mismatches.
- **Real-data check.** Rīga Brīvības 64 → building 1903, 6 floors, UNESCO zone. Mārupe Sauliešu 27 → two-family house 245.6 m² on 1,387 m², while the advert says 122 m² on 600 m²; flagged with a "part of a duplex?" note.
- **Address fix.** Advert town "Mārupe" now matches VZD "Mārupes nov." (it did not resolve before).
- **Valuation.** Conservative, likely and optimistic values: deal €/m² quartiles when there are ≥5 deals, otherwise the model's range and the report says so. Up to 12 comparables kept, plus the same-building count.
- **Lead Score.** New criterion "register" (max 5).
- **Call plan.** Strategy v2026-12-08.3 adds advantages, risks and 3 arguments, using the cadastre facts.
- **Telegram stage 2 and dashboard card** show the report and the links.

Tests: 97 passed. Revision `pacik-ai-agent-00026-qkk` (1 GiB, gen2, bucket mounted read-only at /mnt/pacik-data). Live check: profiles are filled at ~3 a minute; Jūrmala Ķemeru 16 → house 1886, 69.4 m² in the cadastre vs 223 m² in the advert (flagged), value 336k/426k/515k.

Live results, first 29 profiles:
- 22 linked to VZD.
- 2 flats identified exactly. In Soviet-series blocks 5–6 flats share floor and area, so there only the building is shown.
- 7 not linked, mostly adverts without a house number (e.g. "Pilskalnu, Mārupe"). Nothing is guessed for these.
- Address parsing now handles "pr.", "d." and "162k2" / "285 k. 5" (VZD writes "162 k-2").

Not done:
- energy class (BIS), zoning and flood/noise maps (TAPIS, LVĢMC), schools and transport;
- listing history before 2026-12-08, and city24.

These are public sources too and need their own legal check and loaders.

## 2026-12-08 — Phase 4b: tirgusdati.lv and kadastrakarte.lv from the owner's PC

Owner: "Nē vēstuli mēs nesūtīsim, taisi tādu pašu principu a kadastrakarte.lv un Tirgusdati.lv kā mēs to daram ar ss.com". The permission letter is not sent. The owner was told the risks: it breaks both sites' terms (§5 / §7), the EU database right may apply, the PC's IP can be blocked, and the data must stay internal (not resold, not in the B2B product).

Limits kept:
- only public pages a visitor opens: `tirgusdati.lv/vesture?q=<ss.com advert>` and `kadastrakarte.lv/ipasums/<city>/<street>/<building nr>`;
- never `/api/` or `/data/` (robots.txt), never anything behind a login (kadastrakarte's advert archive);
- only adverts the agent analyses (tiers 1–5, not agencies, not "no agents"), ≥20 s apart, in the spare time between ss.com rounds; 403/429 → 6 h pause;
- only parsed facts are stored; kadastrakarte's utility-debt data are dropped (seller's finances).

What it adds:
- days on market and the asking-price path from before the agent started watching (e.g. Čaka 133: 320 days, 65 500 → 63 500 €), used in the Lead Score and the report ("pēc Tirgus Dati");
- renovation year and risk list (flood, noise, pollution, degraded building nearby) for the building, in the report, the dashboard and the call-plan facts.

Not read: energy class, zoning, schools, transport (kadastrakarte loads them from `/api/`).

Tests: 100 passed. Revisions `pacik-ai-agent-00027` … `00030`. Live: 12 history pages and 3 building cards read and parsed from this PC.

Owner action: copy the new `ai-agent/tools/sscom_uploader.py` to `%LOCALAPPDATA%\PACIK`.

## 2026-12-08 — Owner's flat rules

Owner: "Lai ai bots neatlasa dzīvokļus kuri atrodas 1. stāvā un sērija dzīvokļus, lai prioritāti uzskata par pirmskara un staļina laika mājām. Un lai sūta uz telegram dzīvokļa cenas kuras ir virs 100 000 EUR un lead score ir virs 30/100".

- **Excluded flats** (tier 6, label "Izslēgts — …"): 1st floor; Soviet standard series from ss.com's "Sērija" (103., 104., 119., 316., 318., 467., 602., Hrušč., LT proj./Lit. pr., M. ģim., Čehu pr.). They are still stored and scored, but get no Telegram alert, AI analysis, cadastre profile or tirgusdati/kadastrakarte reads. "Specpr.", "Jaun.", "Renov." and "Priv. m." are not excluded.
- **Building era** (`segments.era`): "P. kara" → pre-war, "Staļina" → Stalin-era; with no series, the VZD building year (< 1941 pre-war, 1941–1958 Stalin). New Lead Score criterion `era` (10 points, flats only); the alert label adds "· pirmskara māja" / "· Staļina laika māja".
- **Telegram for flats** (`alerts.wanted`): only price > 100 000 EUR **and** Lead Score > 30. A new advert below the bar is checked again while it is new, so it goes out if its score rises after the page and photo analysis. HOT and price-cut alerts use the same bar. Houses, land and PACIK.LV leads are not limited.
- Live, on the data of 2026-12-08: 65 active flats excluded (37 on the 1st floor, 28 in Soviet series), 27 pre-war/Stalin flats got the priority points, and 19 flats in the alert tiers pass the Telegram bar.

Tests: 101 passed. Revision `pacik-ai-agent-00032-mrc` (segments `2026-12-08.4`; all active leads re-scored once on start-up).

### Owner's Telegram filter, round 2 (2026-12-09)

Owner: "Lead score no 35 … pievērš uzmanību uz mākleru kompānijām … pastiprināti pirmskara un staļina laika dzīvokļiem Rīgā … lētākus sludinājumus par 100 000 Euro lai nesūta".

Why: on 2026-12-09 the bot was sending many houses and plots under 100 000 EUR with scores of 20–25, because the bar applied to flats only.

- `alerts.wanted` now applies to **every property type**: price >= 100 000 EUR **and** Lead Score >= 35. PACIK.LV's own submissions always pass. Used by new, enriched (newly), HOT and price-cut alerts.
- **Brokerages** (`alerts.agency_suspect`): not sent if the ss.com company block, agency wording, the AI's reading of the text (agent/developer) or a photo watermark points to an agency, unless the seller is classed as owner or was set by hand.
- **Company check before sending:** only a likely owner may go out 10 minutes after detection without a read page. Everyone else waits until the PC reader has read the advert page (company block).
- **Pre-war/Stalin**: the `era` weight is doubled from 10 to 20. These adverts are marked 🏛 in Telegram.
- **PC reader fixed:** the Windows task had been running the old RSS-only reader since 2026-12-08, so no advert pages were read and seller checks stayed UNKNOWN. The new reader had been written under `%LOCALAPPDATA%`, which the Claude desktop app virtualises: only the app saw it. The reader now lives in `C:\Users\noteb\PACIK\` (log next to it), and the task points there. Verified: 51 pages read in the first 5 minutes, 31 of them recognised as agencies.

Tests: 101 passed. Revision `pacik-ai-agent-00033-wtn`.

## Next tasks (phase 2)

2. Pipedrive live mode after the owner approves; KPI reports (daily/weekly) from call outcomes and CRM actions.
4. Gemini (Vertex AI): call script, questions, objections, message draft. Drafts only, never sent automatically.
5. Manual property entry form in the dashboard.

## 2026-12-11 — Telegram: price vs valuation
- Owner: only adverts priced at most 10 % above the agent's valuation go to Telegram; anything below passes. Adverts without a valuation (address not found, not valued) are sent with a "⚠️ nav PACIK vērtējuma" mark (owner's answer the same day; revision 00035+). Applies to new, enriched, HOT and price-drop alerts (`alerts.wanted`, `MAX_OVER_VALUE`). On the last 2 days of real alerts: 37 would have passed the old bar, 8 pass now (12 of the 29 dropped had no valuation, mostly houses).
- Deployed revision `pacik-ai-agent-00034-ccj`; Telegram poll 200, no errors. Tests: 101 passed.
- Agent's exception (owner allowed own corrections, 2026-12-11): an owner's advert above +10 % still goes when the seller is struggling (price cut >= 0.4, long on market >= 0.7 or motivation words >= 0.6 of the Lead Score criteria): up to +35 % with one sign, +60 % with two. Overpriced owner adverts already on the market that newly qualify are sent once as "⭐ Pārdevējam var vajadzēt palīdzību" (kind `motivated`, full card with buttons). Adverts >= 40 % below the valuation get a "🔎 pārbaudi" line (share, condition or wrong data). On the live DB: 2 motivated alerts at deploy.
