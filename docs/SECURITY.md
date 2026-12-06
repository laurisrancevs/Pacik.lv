# PACIK.LV — Security and privacy

Last updated: 2026-12-06.

## In place

- HTTPS only (Cloud Run).
- Firestore rules allow create-only access to `submissions` and `leadEvents`:
  - field allow-lists and types;
  - phone length;
  - required privacy consent;
  - an exact list of sale answers;
  - `createdAt` must be the server time;
  - `leadEvents` must reference an existing submission.
  Nobody can read, update or delete, and `crmSync` is server-only.
- The API validates its inputs with FastAPI/pydantic, uses parameterised SQLite queries, and has
  per-IP rate limits (search 120/min, valuation 30/min, CRM sync 10/min).
- Debug endpoints are hidden (404) in production.
- CRM data is read server-side from Firestore, never taken from the browser. Notes are HTML-escaped.
  Pipedrive errors are logged without the token or personal data.
- Secrets: the Pipedrive token is only in Secret Manager. The service account can access that one
  secret only. No secrets are in the repo.
- Consent: separate privacy and marketing checkboxes. The consent version is stored with each lead.
- Budget alert at 50 EUR per month.

## Open items (by priority)

1. **Privacy policy**: published 2026-12-06 at `/privatums` (`address-api/privatums.html`), linked from
   the consent checkbox and the footer. Controller: "PACIK.LV" (no personal name), infoparcik@gmail.com (owner's choice,
   no company details). Still needs a lawyer's review.
2. Done 2026-12-06: leads are stored only in the EU database `pacik-eu` (europe-west1, delete
   protection on). The old US `(default)` database is empty and locked (deny-all rules).
3. Done 2026-12-06: **retention**. `address-api/retention.py`, run monthly (1st, 03:00 Europe/Riga) by
   Cloud Scheduler job `pacik-lead-retention` (europe-west1) calling `POST /internal/retention`. Only a
   Google-signed OIDC token of `pacik-retention@pacik-lv.iam.gserviceaccount.com` (no IAM roles) with
   audience `RETENTION_AUDIENCE` is accepted (env `RETENTION_INVOKER` / `RETENTION_AUDIENCE`). It deletes
   submissions, their leadEvents and crmSync 24 months after the last contact, and the Pipedrive lead
   while it is still unconverted and not updated for 24 months. Pipedrive persons and deals are kept.
   If Pipedrive fails, the Firestore copy is kept for the next run. `?dry_run=true` reports only.
4. **Data subject requests**: write a procedure to find and delete a person in Firestore and Pipedrive.
5. **Anti-spam**: the rate limits are per instance and in memory. If spam appears, add Firebase App
   Check or reCAPTCHA Enterprise. This needs approval, since the paid tier may apply.
6. **CORS** is `*`. Restrict it to the final domain once the brand domain is decided.
7. **Security headers**: CSP, HSTS and X-Content-Type-Options are not set. Add them once inline
   scripts are moved out of `index.html`.
8. **Admin access**: there is no admin panel yet. When one is built, it must use authentication
   (Identity-Aware Proxy or Firebase Auth with allow-listed accounts).
