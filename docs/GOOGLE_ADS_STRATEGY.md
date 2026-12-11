# Google Ads: seller acquisition strategy (Rīga and Pierīga)

Prepared 2026-12-11. Goal: the lowest cost per **qualified seller** (WARM/HOT lead), per **meeting** and per
**signed mediation contract**, not cheap clicks. Nothing here is launched: building new campaigns and any budget
change need the owner's approval (owner's rule, 2026-12-11).

Data rules: every number below is labelled as **real** (from Google Ads / Pipedrive on 2026-12-11) or an
**assumption** (to be replaced by real data after the test). No invented statistics.

## 1. Current state (real, 2026-12-11)

- Live campaign: "PACIK.LV Meklēšana — vērtējums (tests)" (ID 24615370524), €10/day, Maximize clicks with a €1.20
  max CPC, 20 keywords. Status on the evening of 2026-12-11: "Piemērota (notiek pielāgošanās)", meaning the ad was approved and the bid strategy is
  learning. **0 impressions, 0 clicks, €0 spent** so far, so there are no results to analyse yet.
- One Ads conversion action, "PACIK.LV pieteikums (vērtējums)", fired on `generate_lead` (the contact step).
- Pipedrive pipeline "Real estate", stages: 6 New lead → 7 Saziņa uzsākta → **8 Tikšanās ieplānota** →
  9 Tikšanās notikusi → **10 Vienošanās par pārdošanu noslēgta** → 11 Īpašums publicēts/apskates → 12 Rezervēts →
  13 Darījuma noformēšana → won.

## 2. Keyword research (real: Google Keyword Planner, Latvia, Dec 2025 – Nov 2026)

The account is new, so Google only shows volume **ranges**. "Top of page bid" = the range advertisers paid for the
top positions.

### Latvian (language filter: Latvian)

| Keyword | Searches / month | Competition | Top-of-page bid | Intent |
|---|---|---|---|---|
| pārdot dzīvokli (+ "pardot dzivokli") | 100–1 000 | High | €0.39–3.06 | **Seller** |
| dzīvokļa pārdošana | 100–1 000 | Medium | €0.49–1.99 | Seller / buyer mixed |
| pārdot māju (+ "pardot majas") | 100–1 000 | Medium | €0.09–0.69 | **Seller** |
| pārdot zemi | 100–1 000 | Low | €0.45–2.89 | Seller (land) |
| nekustamā īpašuma aģents | 100–1 000 | Medium | €0.57–4.77 | Seller or buyer |
| mākleris | 100–1 000 | Medium | €0.96–3.03 | Mixed (includes stock brokers) |
| ka pardot dzivokli | 10–100 | High | €1.23–3.88 | **Seller (research stage)** |
| kas jāzina pārdodot dzīvokli | 10–100 | High | — | Seller (research) |
| pārdod īpašumu | 10–100 | Medium | €0.88–8.49 | Seller |
| īpašuma novērtēšana | 10–100 | High | €1.00–3.95 | Valuation |
| cik maksā īpašuma novērtēšana | 10–100 | High | €0.39–1.07 | Valuation (may want a certified valuer) |
| mājas pārdošana / māju pārdošana | 10–100 | Medium | €0.07–0.70 | Mixed |
| dzīvokļu cenas rīgā | 10–100 | High | €0.41–1.02 | Price research (owners and buyers) |
| dzīvokļu cenas rīgas centrā | 10–100 | High | — | Price research |
| kadastra vērtība dzīvoklim | 10–100 | Medium | €0.76–1.22 | Tax research (weak) |
| dzīvokļa vērtība | 0–10 | — | — | Valuation |

### Russian (Planner applied the Latvian language filter; real Russian-speaking volume is likely higher)

| Keyword | Searches / month | Competition | Top-of-page bid |
|---|---|---|---|
| риэлтор | 100–1 000 | Medium | €0.59–2.07 |
| продать квартиру | 10–100 | High | €2.06–6.80 |
| продать квартиру в риге | 10–100 | High | €1.28–6.43 |
| продажа квартиры | 10–100 | Medium | €0.30–1.96 |
| цены на квартиры в риге | 10–100 | Medium | €0.15–1.34 |
| агентство недвижимости | 10–100 | Medium | €0.17–0.66 |
| продать дом | 10–100 | Low | — |

### What the data says

1. **Seller-intent search volume in Latvia is small**: the core seller terms add up to roughly 1 000–3 000
   searches a month nationwide, and Rīga plus Pierīga is a part of that. Four separate campaigns each get only a little
   traffic, and smart bidding needs about 15–30 conversions a month per campaign to learn. So keep the structure,
   but start with **shared budget and manual CPC caps** and merge any campaign that stays below about 5 leads a month.
2. Russian seller terms are the **most expensive** (up to €6.80 at the top) because agencies compete for them.
3. "pārdot māju" is **cheap** (€0.09–0.69): the best value per click for house sellers.
4. Pure price-research terms ("dzīvokļu cenas rīgā") are cheap and bring owners at an early stage. They feed the
   free valuation, but more of them are buyers, so they get a lower bid and their own campaign.

## 3. Campaign structure (proposal; nothing built yet)

All campaigns: Search only (no Display/partners), location **"presence"** (people physically there), Latvian and
Russian ad languages as noted, ad schedule 07:00–23:00, desktop and mobile, auto-tagging on, final URL suffix
`utm_source=google&utm_medium=cpc&utm_campaign={_camp}&utm_term={keyword}&utm_content={creative}` (custom
parameter `_camp` per campaign), so every lead in Pipedrive shows its campaign and keyword.

| # | Campaign | Geo | Keywords (phrase/exact, plus 1–2 broad in tests) | Landing page |
|---|---|---|---|---|
| 1 | LV — Dzīvokļu pārdevēji Rīgas centrā | Rīga: Centrs, Vecrīga, Klusais centrs, Avoti, Grīziņkalns (radius ≈3 km) | "pārdot dzīvokli centrā", "pārdot dzīvokli rīgas centrā", "dzīvokļa pārdošana centrā", "pārdot dzīvokli vecrīgā", "nekustamā īpašuma aģents rīgas centrs" + the general seller terms **only within this geo** | `/riga/centrs` (area page with prices and the valuation form) |
| 2 | LV — Dzīvokļu pārdevēji Rīgā | Rīga (excluding the #1 radius) | "pārdot dzīvokli", "pārdot dzīvokli rīgā", "ka pardot dzivokli", "kas jāzina pārdodot dzīvokli", "pārdod īpašumu", "nekustamā īpašuma aģents rīgā", "mākleris rīgā" | `/` (valuation) or the matching area page |
| 3 | LV — Māju pārdevēji Rīgā un Pierīgā | Rīga + Pierīga municipalities (Mārupe, Ķekava, Salaspils, Stopiņi/Ropaži, Ādaži, Carnikava, Babīte, Olaine, Sigulda, Jūrmala) | "pārdot māju", "māju pārdošana", "pārdot privātmāju", "pārdot māju pierīgā", "pārdot māju mārupē" etc., "pārdot zemi", "pārdot zemes gabalu" | `/` with house type preselected (small change needed: `/?tips=maja`) |
| 4 | LV — Bezmaksas īpašumu vērtēšana | Rīga + Pierīga | "dzīvokļa vērtība", "īpašuma vērtība", "cik maksā mans dzīvoklis", "dzīvokļu cenas rīgā", "dzīvokļu cenas rīgas centrā", "īpašuma novērtēšana bez maksas" | `/` and `/dzivoklu-cenas` |
| 5 | RU — Продавцы квартир и домов | Rīga + Pierīga | "продать квартиру", "продать квартиру в риге", "продажа квартиры рига", "продать дом", "оценка квартиры", "сколько стоит моя квартира", "риэлтор рига" | **Russian landing page needed** (`/ru`): not built yet, see 8 |

The existing test campaign becomes #4 (it already targets valuation keywords) to keep its history.

### Ad groups and ads

One theme per ad group (e.g. "pārdot dzīvokli", "aģents/mākleris", "kā pārdot"). Each ad group gets **2 responsive
search ads** testing different offers:

- **Offer A, "free valuation in 2 minutes"** (low threshold, more leads).
- **Offer B, "free viewing and real sale price from a specialist"** (fewer but warmer leads).

Headlines (≤30 characters, all checked):

- Centre: "Pārdod dzīvokli Rīgas centrā?", "Pirmskara un jūgendstila mājas", "Centra dzīvokļu speciālists",
  "Pēc VZD darījumiem tavā mājā", "Bezmaksas apskate un cena", "Uzzini reālo tirgus cenu".
- Rīga: "Pārdod dzīvokli Rīgā?", "Cik maksā tavs dzīvoklis?", "Reāli darījumi tavā mājā",
  "Vietējais NĪ aģents Rīgā", "Uzzini cenu pirms pārdošanas", "Bezmaksas vērtējums 2 min".
- Houses: "Pārdod māju Rīgā vai Pierīgā?", "Cik maksā tava māja?", "Mājas vērtība bez maksas",
  "Reāli darījumi tavā apkārtnē", "Pārdod māju par labāko cenu", "Mājas un zemes pārdošana".
- Valuation: "Īpašuma vērtība bez maksas", "Dzīvokļa cena 2 minūtēs", "Pēc reāliem VZD darījumiem",
  "Tirgus, nevis kadastrālā cena", "Uzzini, par cik vari pārdot".
- RU: "Продаёте квартиру в Риге?", "Узнайте реальную цену", "Бесплатная оценка за 2 мин",
  "По реальным сделкам VZD", "Бесплатный осмотр и цена", "Агент недвижимости в Риге".

Descriptions (≤90 characters):

- LV: "Bezmaksas tirgus vērtība pēc reāliem darījumiem tavā ēkā un apkaimē. Rezultāts uzreiz." /
  "Gribi precīzu cenu? NĪ speciālists apskatīs īpašumu un pateiks cenu. Bez maksas." /
  "Palīdzam pārdot: cena, foto, sludinājumi, pircēji, darījums. Pirmā tikšanās bez maksas."
- RU: "Бесплатная рыночная оценка по реальным сделкам в вашем доме и районе. Результат сразу." /
  "Нужна точная цена? Специалист осмотрит объект и назовёт цену. Бесплатно." /
  "Поможем продать: цена, фото, объявления, покупатели, сделка. Первая встреча бесплатно."

Assets: sitelinks (Dzīvokļu cenas, Rīgas centrs, Teika, Jūrmala, Pieteikt apskati), callouts ("Bez maksas",
"Bez saistībām", "Reāli VZD darījumi", "Rezultāts 2 minūtēs"), a call asset with the owner's phone **only after the
owner agrees** (calls during working hours), and an image asset with the owner's photo once he has one.

## 4. Negative keywords (shared list for all campaigns)

Renting: īre, īrēt, izīrē, izīrēt, īrē, īrnieks, īres, nomā, noma, aренда, снять, сдать, сниму, посуточно.
Buying: pirkt, nopirkt, pērku, pērk, iegādāties, купить, куплю, покупка.
Jobs and education: darbs, vakance, vakances, alga, kursi, apmācība, licence, kā kļūt, работа, вакансия, курсы.
Wrong "broker": biržas, akciju, forex, kripto, apdrošināšanas, auto, kuģu, брокер, форекс.
Wrong property / service: garāža, garāžu, stāvvieta, birojs (in flat campaigns), noliktava, jaunbūve, jaunie projekti,
zemes nomas, sertificēts vērtētājs, vērtētāja sertifikāts, banka, kredīts, hipotēka, līzings.
Free stuff / research: kadastrālā vērtība (tax research), nodoklis, NĪN, kalkulators nodokļa, vikipēdija, kas ir mākleris.
Other cities (in Rīga campaigns): Liepāja, Daugavpils, Ventspils, Rēzekne, Valmiera, Jelgava, Jēkabpils, Ogre.
Portals and competitors (no bidding on brand names): ss.com, ss lv, city24, nicena, latio, arco, ober-haus.

Review the **search terms report every week** and add every irrelevant query.

## 5. Conversion tracking (built on 2026-12-11 unless stated)

| Stage | How it is measured | Status |
|---|---|---|
| Valuation started | GA4 event `valuation_start` | **Built 2026-12-11** |
| Contact submitted | GA4 `generate_lead` + Ads conversion "PACIK.LV pieteikums (vērtējums)" | Live since 2026-12-10 |
| Valuation received | GA4 `valuation_shown` | Live |
| Warm lead | GA4 `lead_warm` (answer "3–6 mēneši") | **Built 2026-12-11** |
| Hot lead | GA4 `lead_hot` (answer "tuvākajā laikā") | **Built 2026-12-11** |
| Viewing / consultation request | GA4 `consultation_request` | Live |
| Meeting booked | Pipedrive deal reaches stage 8 "Tikšanās ieplānota" | Offline upload, to build (6) |
| Mediation contract signed | Pipedrive stage 10 "Vienošanās par pārdošanu noslēgta" | Offline upload, to build (6) |
| Deal closed | Pipedrive deal status "won", value = commission | Offline upload, to build (6) |

In Google Ads, import `lead_warm`, `lead_hot` and `consultation_request` from GA4 as **secondary** conversions first
(they do not change bidding). Once the offline stages arrive, make "meeting booked" the primary goal (with values
for hot and warm leads, meetings and contracts) and switch to Maximize conversions or tCPA. Values are an
**assumption** until real conversion rates exist: lead €0, warm €30, hot €80, meeting €150, contract €600,
deal = real commission.

**Google Tag Manager: not added.** The site already sends events with gtag, behind its own consent banner
(`consent.js`, Consent Mode). GTM would add a second tag layer and more work without a measurable gain.
Reconsider only if a non-technical person must add tags themselves.

### Lead source with every lead (built 2026-12-11)

The website saves `attribution` with each lead: UTM tags, landing page, referrer host, and **gclid/gbraid/wbraid
only when the visitor accepted ad cookies**. The Pipedrive note shows "Piesaistes avots", campaign, keyword and the
click id. The owner's Telegram alert shows the source but never the click id. Firestore rules allow only these
fields (tested with the Rules API before release).

## 6. Pipedrive → Google Ads offline conversions (design, not built)

Lean option, with no Google Ads API developer token: a **Google Ads script** inside the Ads account, run daily at
06:30, which:

1. calls a private PACIK endpoint (`/internal/ads/offline-conversions`, shared secret in the script properties,
   never in git) that returns rows `gclid, conversion name, time, value` for leads whose Pipedrive person has a deal
   that reached stage 8 / stage 10 / won since the last run (matched via `crmSync.person_id`, click ≤ 90 days old);
2. uploads them with `AdsApp.bulkUploads().newCsvUpload` as offline click conversions;
3. posts yesterday's spend, clicks, impressions and conversions per campaign, keyword and search term to
   `/internal/ads/daily-stats`, which stores them for the admin panel and the morning Telegram report.

**Legal pre-condition:** sending click ids back to Google with the outcome of a lead is new processing. Before the
first upload, the privacy policy needs a sentence about it (with ad-cookie consent as the legal basis), and the
owner must approve the text. Only leads that gave ad-cookie consent have a gclid at all.

## 7. Admin panel and morning report (design, not built)

- **Admin panel → "Google Ads"** (in the existing PACIK AI Agent dashboard, behind IAM): spend, clicks, CPC,
  leads, WARM/HOT, meetings, contracts, commission, by campaign, keyword and day; cost per lead, per qualified lead,
  per meeting and per contract; ROAS = commission ÷ spend. Data: the daily stats from (6) joined with Firestore
  leads (`attribution.utm_campaign`) and Pipedrive stages.
- **Morning Telegram report (08:00)**: yesterday and the last 7 days: spend, clicks, leads, WARM/HOT, cost per
  qualified lead, the 3 worst keywords or search terms, and suggested actions. It uses the same bot as the agent's
  morning plan. Facts only, no client contacts.

## 8. Work still to build

1. Russian landing page `/ru` (same valuation flow, translated texts, `hreflang`). This is a precondition for
   campaign 5.
2. `/?tips=maja` preselects the house type (campaign 3).
3. Endpoints `/internal/ads/offline-conversions` and `/internal/ads/daily-stats`, the Ads script, the admin
   section and the morning report.

## 9. 30-day test with €600, and alternatives

Real inputs: the bid ranges above. Assumptions (to be replaced after 30 days): average CPC €1.20, 6% of clicks leave
contacts, 25% of leads are WARM/HOT, 40% of those agree to a meeting, 25% of meetings sign a contract, average
commission €3 000.

| Monthly budget | Daily | Clicks | Leads | WARM/HOT | Meetings | Contracts | Cost / qualified lead | Cost / meeting |
|---|---|---|---|---|---|---|---|---|
| €300 | €10 | ~250 | ~15 | ~4 | ~1–2 | ~0.4 | ~€80 | ~€200 |
| **€600** | **€20** | **~500** | **~30** | **~7–8** | **~3** | **~0.75** | **~€80** | **~€200** |
| €1 000 | €33 | ~800* | ~45 | ~11 | ~4–5 | ~1.1 | ~€90 | ~€220 |
| €2 000 | €66 | ~1 400* | ~75 | ~18 | ~7 | ~1.8 | ~€110 | ~€280 |

\* Above roughly €800 a month, seller-intent searches in Rīga and Pierīga run out (see 2). Extra money then buys
broader, more expensive and less qualified clicks, so the cost per qualified lead rises. €2 000 makes sense only
together with the Russian campaign, Performance Max/YouTube remarketing or a wider area.

Split of €600 (if approved): #2 Rīga flats 30%, #1 centre 20%, #3 houses 20%, #4 valuation 15%, #5 RU 15% (from the
day `/ru` exists; until then that share goes to #2 and #3).

Test calendar: week 1: launch and check search terms daily. Week 2: negatives, pause keywords with ≥€20 spend
and 0 leads. Week 3: compare offer A and offer B (leads and WARM/HOT share). Week 4: move budget to the
campaign with the lowest cost per qualified lead, then decide on Maximize conversions.

## 10. Optimisation algorithm (rules for the daily job; to build with 6–7)

Inputs per keyword, search term, ad and campaign: spend, clicks, leads, WARM/HOT, meetings, contracts, commission
(last 7 and 30 days).

1. **Stop wasting**: a keyword or search term with spend ≥ 2× the target cost per qualified lead (start: €160) and
   0 qualified leads → suggest pausing it or adding it as a negative. Search terms containing a negative-list word
   → suggest a negative at once.
2. **Low CTR**: an ad with CTR < 50% of its ad group average after ≥ 300 impressions → suggest replacing it.
3. **Winners**: cost per qualified lead < 70% of the target with ≥ 3 qualified leads → suggest +15% bid or budget,
   if the budget-limited lost impression share is > 10%.
4. **Budget reallocation** (weekly): rank campaigns by cost per meeting (or per qualified lead while meetings are
   fewer than 5). Suggest moving 10–20% of budget from the worst to the best, never below €5/day per campaign.
   Total budget unchanged.
5. **Significance guard**: no suggestion on fewer than 20 clicks, or within 7 days of a change.
6. **ROAS check** (monthly): commission from won deals ÷ spend by campaign. Below 1.0 after 90 days → suggest
   stopping that campaign.

Every suggestion goes to the owner (Telegram or admin panel). The job **never changes bids or budgets by itself**:
the owner approves each budget change.

## 11. Competitor research: status

Not done in depth yet. Next: check the Google Ads Transparency Center and live Rīga search results (desktop and
mobile, LV and RU) for "pārdot dzīvokli", "продать квартиру в риге" and "nekustamā īpašuma aģents", and record who
advertises, their offers and landing pages. Known players in the market (whether they advertise is not verified):
NiCena.lv, Latio, Arco Real Estate, Ober-Haus, Baltic Sotheby's, City24 and SS.COM portals.
