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

1. **Privacy policy**: draft in `docs/legal/privatuma-politika-MELNRAKSTS.md`; it needs legal review,
   then a `/privatums` page and a link from the consent text.
2. **Old US copy**: since 2026-12-06 leads are stored in the EU database `pacik-eu` (europe-west1,
   delete protection on). The US `(default)` database still holds the 14 pre-migration submissions;
   delete them after the owner approves.
3. **Retention**: no automatic deletion yet. Propose 24 months for non-client leads, and the same in
   Pipedrive.
4. **Data subject requests**: write a procedure to find and delete a person in Firestore and Pipedrive.
5. **Anti-spam**: the rate limits are per instance and in memory. If spam appears, add Firebase App
   Check or reCAPTCHA Enterprise. This needs approval, since the paid tier may apply.
6. **CORS** is `*`. Restrict it to the final domain once the brand domain is decided.
7. **Security headers**: CSP, HSTS and X-Content-Type-Options are not set. Add them once inline
   scripts are moved out of `index.html`.
8. **Admin access**: there is no admin panel yet. When one is built, it must use authentication
   (Identity-Aware Proxy or Firebase Auth with allow-listed accounts).
