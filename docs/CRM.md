# PACIK.LV — Pipedrive integration

Last updated: 2026-12-06. Code: `address-api/crm.py`, endpoint in `address-api/app.py`, tests in
`address-api/tests/test_crm.py` (fake Firestore and fake Pipedrive; no real CRM calls).

## Flow

1. The website saves the lead in Firestore `submissions`, then calls
   `POST /v1/leads/{submissionId}/sync`.
2. When the visitor answers "Vai apsver sava īpašuma pārdošanu?" or asks for a consultation, the site
   writes a `leadEvents` document and calls the same endpoint again.
3. The server reads the documents itself, so the browser cannot inject CRM data. It values the property
   server-side and then:
   - finds the person by exact phone (`GET /api/v2/persons/search`) or creates one (`POST /api/v2/persons`);
   - creates one lead per submission (`POST /v1/leads`), with value = estimated value in EUR;
   - adds an HTML note with all form fields, the valuation range, confidence and consents;
   - adds a note for each new event;
   - sets the priority:

     | Sale answer | Priority | Follow-up activity |
     |---|---|---|
     | "Vēlos pārdot tuvākajā laikā" | HOT | yes |
     | "Apsveru pārdošanu tuvāko 3–6 mēnešu laikā" | WARM | yes |
     | "Tikai interesējos" | COLD | no |
     | Consultation request | at least WARM | yes |

   - The priority is set as a lead label named HOT, WARM or COLD (case-insensitive) when the account has
     such labels. The title is always prefixed with `[HOT]`, `[WARM]` or `[COLD]`.
   - The follow-up activity (`POST /api/v2/activities`) uses the "Follow-up" activity type, else "call".
     It is due today (Riga time).

## Duplicate control and failure handling

- The `crmSync/{submissionId}` collection is server-only: the Firestore rules have no match for it, so
  clients are denied. It stores the lead id, person id, priority, the events already sent and whether
  the activity was created.
- A Firestore transaction claims the document before syncing. A parallel call gets `busy`, and the
  site retries up to 3 times.
- The lead id is stored right after the lead is created. A later failure never creates a second lead,
  and the next call finishes the missing steps.
- Only submissions younger than 48 hours can start a sync (`expired` otherwise). The endpoint is limited
  to 10 calls/min per IP, and the path id must match `[A-Za-z0-9]{10,40}`.
- Pipedrive errors return 502 `crm_error`. The log line holds only the method, path and status: never
  the token or personal data.

## Token

- Secret Manager secret `pipedrive-api-token` in project `pacik-lv`, europe-west1. It is created empty.
  The Cloud Run service account has `secretAccessor` on this secret only.
- The service re-reads the secret every 5 minutes. Adding a version enables the CRM without a redeploy.
  Until then the endpoint returns `crm_disabled`.
- To connect (owner):
  1. In Pipedrive, open Personal preferences → API and copy the token.
  2. In Google Cloud Console, open Secret Manager → `pipedrive-api-token` → New version, paste the token
     and save.
  The token is never pasted into chat, committed or logged.
- Budget: API calls cost 5–40 tokens each. One lead costs about 60–100. The Lite budget is 30,000
  tokens × seats per day.

## Testing without polluting the CRM

Unit tests use fakes. For an end-to-end check after the token is added:
1. Submit one form with the owner's own phone number.
2. Check the lead in Pipedrive.
3. Archive the lead.

## Verified in production (2026-12-06)

- The token is secret version 2; version 1 (a wrong value) is disabled.
- The owner's test submission produced:
  - one lead `[WARM] PACIK.LV — …` (sale answer "Tikai interesējos" plus a consultation request, so WARM),
    with the Pipedrive label "Warm", value in EUR and the existing person linked by phone;
  - 3 notes;
  - 1 "Call" activity due the same day. The account has no "Follow-up" activity type, so the fallback
    `call` is used.
- A repeat sync added nothing.
- Pipedrive path note: leads, notes and leadLabels answer only under `/v1/...`; `/api/v1/...` returns 404.
  Persons and activities use `/api/v2/...`.

## Not done

- Commission (EUR and %) is not computed: the owner's commission rate is not known yet.
- No periodic reconciliation job yet. A lead whose sync calls all failed stays only in Firestore.
  Add a scheduled sync for `submissions` without a `crmSync` document.
