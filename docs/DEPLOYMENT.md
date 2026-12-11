# PACIK.LV — Deployment

## Pipeline

1. Work on a feature branch and run the unit tests locally (`pytest`). GitHub Actions `unit-tests.yml`
   runs them on every push.
2. Merge (fast-forward) into `main` and push.
3. Cloud Build triggers deploy only on branch `^main$` (anchored on 2026-12-06):
   - `cloudrun-pacik-address-api-…` builds `address-api/` and runs `gcloud run services update --image`;
   - `cloudrun-pacik-lv-…` builds the root nginx image.
   Env vars, secrets and resources set on the services persist across deploys.
   Since 2026-12-08 `pacik-address-api` runs gen2 with `gs://pacik-lv-address-data` mounted read-only at
   `/mnt/pacik-data` (volume `pacikdata`). The result page's register facts read
   `/mnt/pacik-data/cadastre/agent_cadastre.db` (built by `ai-agent/tools/build_cadastre_db.py`). Without the
   mount the block is simply hidden; valuations are unaffected.
4. A new API revision takes 3–5 minutes to become ready, because it downloads about 9 GB at start.
5. Verify:
   - `GET /health`;
   - one valuation each for an apartment, a house and land;
   - `GitHub Actions → PACIK API smoke tests` (also runs daily at 04:17 UTC).

## Rollback

```powershell
gcloud run revisions list --service=pacik-address-api --region=europe-west1 --limit=5
gcloud run services update-traffic pacik-address-api --region=europe-west1 --to-revisions=<REVISION>=100
```

After a rollback, the next push to `main` deploys again. Revert the commit as well.

## Firestore rules

The rules are not deployed by CI.
1. Test them with the Firebase Rules test API (`projects/pacik-lv:test`).
2. Create a ruleset and PATCH the release `projects/pacik-lv/releases/cloud.firestore/pacik-eu` (the EU
   database the site uses; `cloud.firestore` is the old US `(default)` database, which keeps the
   deny-all `firestore-default-deny.rules`: never point it at `firestore.rules`).
3. Record the previous ruleset id in PROJECT_STATUS.md for rollback. Rollback means pointing the
   release back at that id.

Deploy the rules **before** a website change that sends new fields.

## Google Search Console

Property `https://pacik.lv/` (owner's Google account) is verified by the
`<meta name="google-site-verification">` tag in `index.html` (both copies) and by the route
`/google276c4f9c3e9dd68d.html`. Removing both un-verifies the property. Sitemap: `/sitemap.xml`
(built from the apartment price pages at startup).

## Analytics and ads measurement

`address-api/consent.js` loads GA4 `G-XPPV7PMFTT` only after the visitor accepts cookies. Google Ads account 963-025-1119
(`AW-18628174895`) is linked to GA4; `generate_lead` also fires the Ads conversion "PACIK.LV pieteikums (vērtējums)"
(label in `consent.js`). Enhanced conversions are off on purpose (no e-mails to Google).
Never send name, phone, e-mail or address to Google.

## Secrets

The Secret Manager secret `pipedrive-api-token` is read at runtime and re-checked every 5 minutes. A
new version takes effect without a redeploy. The owner adds versions in the console; secrets are
never committed or pasted into chat.

## Costs and budget

- Budget "PACIK-LV-monthly": 50 EUR per month on project `pacik-lv`. Email alerts go to billing admins
  at 50%, 90% and 100% of actual spend, and at 100% of forecast.
- The main cost driver is Cloud Run instance time at 4 vCPU / 16 GiB. Instances scale to 0 when idle,
  but each cold start loads all the data. Cloud Scheduler `pacik-site-warmup` (`*/5 * * * *`, GET `/health`
  on the run.app URL, no auth) keeps an instance warm; with request-based billing the idle time is free.
- Before scaling traffic, re-estimate costs and consider a slimmer cadastre lookup (ARCHITECTURE.md).

## Not in place yet

- Staging service. Plan: a second Cloud Run service `pacik-address-api-staging` deployed from branch
  `^staging$` with min 0 instances.
- Automated data refresh and failure alerts.

## Public domain (since 2026-12-06)

- `https://pacik.lv` is served by Firebase Hosting site `pacik-lv` (custom domain, managed certificate).
  The hosting release forwards every path to Cloud Run `pacik-address-api` (europe-west1); see
  `firebase.json`. Hosting holds no files, so code deploys need no hosting release.
- `www.pacik.lv` is a Firebase custom domain that redirects to `pacik.lv`. It needs the DNS record
  `www CNAME pacik-lv.web.app` at the DNS provider (`ns1/ns2.dns.lv`), added by the owner.
- `parcik.lv` and `www.parcik.lv` (owner's request 2026-12-11) are Firebase custom domains that redirect to
  `pacik.lv`, created through the Hosting API. On 2026-12-11 `parcik.lv` was registered and active but had **no
  nameservers delegated** (NXDOMAIN). The owner has to set its nameservers (e.g. `ns1.dns.lv` / `ns2.dns.lv`, like
  pacik.lv) and add: `parcik.lv A 199.36.158.100`, `parcik.lv TXT hosting-site=pacik-lv`,
  `www CNAME pacik-lv.web.app`. Firebase then verifies and issues the certificate itself.
- The page still calls the API directly at the run.app URL (`PACIK_API` in `index.html`).
- Released with the Hosting REST API (version with only `config`, finalize, release), because the
  Firebase CLI is not installed. `firebase deploy --only hosting` with `firebase.json` gives the same
  result (create an empty `hosting-public/` folder first).
- The Firebase CDN caches responses that send `Cache-Control: public` (images 7 days, `/privatums`
  10 minutes). A new hosting release purges the cache: run `fbrelease`-style REST calls (new version
  with the same config, finalize, release) or `firebase deploy --only hosting`.
