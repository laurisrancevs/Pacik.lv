# Google Ads — first test campaign (live since 2026-12-11)

Status 2026-12-11: campaign 24615370524 "PACIK.LV Meklēšana — vērtējums (tests)" in Google Ads account
963-025-1119. Created paused; **enabled on 2026-12-11 after the owner's "jā, ieslēdz"**, start date moved to
2026-12-11. Right after enabling, status was "Gaida" with the ad "Tiek pārskatīts" (Google ad review). Review the
results after 3 weeks (see the end of this file).

As built (differences from the plan below): one ad group ("Reklāmu kopa 1") holding all 20 keywords instead of four;
AI Max off; ad schedule still "all day" (07–23 not set); the +20% Rīga bid adjustment not set; display path
`pacik.lv/vertejums`; 27 campaign-level negative keywords (the list below plus inflected forms). Billing → Promotions
showed no promotion on 2026-12-11.

## Settings

| Setting | Value |
|---|---|
| Campaign type | Search only (Display Network and Search Partners off) |
| Goal | Leads; conversion = GA4 `generate_lead` (or the Ads conversion tag, see `consent.js` `ADS_ID`/`ADS_LEAD_LABEL`) |
| Budget | €10/day (≈ €304/month); test for 3 weeks, then review |
| Bidding | Weeks 1–3: Maximize clicks with max CPC €1.20. After ~30 conversions: Maximize conversions (target CPA from the test) |
| Locations | Latvia, "presence: people in or regularly in" (not "interest"). Bid +20% for Rīga and the Pierīga municipalities |
| Language | Latvian (the site is Latvian only) |
| Ad schedule | All days 07:00–23:00 |
| Final URL | https://pacik.lv/ (UTM added automatically by auto-tagging; keep auto-tagging on) |

## Ad groups and keywords (phrase match "…" and exact match […])

1. **Dzīvokļa vērtība**: "dzīvokļa vērtība", "dzīvokļa novērtēšana", [cik maksā mans dzīvoklis], "par cik pārdot dzīvokli",
   "dzīvokļa tirgus vērtība", "dzīvokļa cenas novērtējums", "novērtēt dzīvokli"
2. **Īpašuma vērtība**: "nekustamā īpašuma novērtēšana", "īpašuma vērtība", "mājas vērtība", "mājas novērtēšana",
   "zemes vērtība", "īpašuma tirgus vērtība"
3. **Pārdošana**: "pārdot dzīvokli", "kā pārdot dzīvokli", "dzīvokļa pārdošana rīgā", "pārdot māju"
4. **Cenas apkaimēs** (final URL `/dzivoklu-cenas`): "dzīvokļu cenas rīgā", "dzīvokļu cenas 2026", "kvadrātmetra cena rīgā"

Negative keywords (campaign level): īre, īrēt, izīrē, nomāt, kredīts, hipotēka, kalkulators kredīta, vakance, darbs,
kursi, apmācības, sertificēts vērtētājs, vērtētāju asociācija, nodoklis, kadastrālā vērtība, bezmaksas sludinājumi,
ss.com, ss lv, city24, pirkt, nopirkt.

## Responsive search ad (all lengths checked: headlines ≤ 30, descriptions ≤ 90 characters)

Headlines:
Par cik pārdot dzīvokli? · Dzīvokļa vērtība bez maksas · Uzzini īpašuma vērtību · Bezmaksas vērtējums 1 min ·
Reāli VZD darījumu dati · Mājas un zemes vērtība · Dzīvokļa cena tavā ēkā · Bez saistībām, bez maksas ·
Apsver pārdošanu? · Rīgas apkaimju cenas 2026 · Novērtē dzīvokli tiešsaistē · Cik maksā mans dzīvoklis? ·
Tirgus vērtība tūlīt · PACIK.LV vērtējums · Salīdzini ar kaimiņiem

Descriptions:
- Ievadi adresi un uzzini sava dzīvokļa, mājas vai zemes tirgus vērtību bez maksas.
- Aprēķins balstīts uz reāliem VZD darījumiem tavā ēkā un apkārtnē. Rezultāts 1 minūtē.
- Plāno pārdot? Saņem bezmaksas vērtējumu un speciālista konsultāciju bez saistībām.
- Dzīvokļu cenas visās Rīgas apkaimēs un Latvijas pilsētās pēc 2026. gada darījumiem.

Sitelinks: Dzīvokļu cenas (`/dzivoklu-cenas`), Cenas Centrā (`/dzivoklu-cenas/riga/centrs`),
Cenas Teikā (`/dzivoklu-cenas/riga/teika`), Cenas Jūrmalā (`/dzivoklu-cenas/jurmala`).

## What to watch after 3 weeks

Cost per lead (`generate_lead`), share of leads answering "warm"/"hot" (`sale_intent`), search terms report (add
negatives weekly), and leads in Pipedrive per €. Stop or change keywords whose cost per lead is more than 2× average.

## Owner steps

1. Create a Google Ads account at ads.google.com with the same Google account as Analytics (choose "expert mode",
   skip the first campaign wizard if possible) and add the payment method.
2. Tell Claude when done: Claude links Ads to GA4, imports `generate_lead` as the conversion and builds this campaign
   paused for the owner to review and switch on.
