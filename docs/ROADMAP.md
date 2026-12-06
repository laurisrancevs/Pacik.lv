# PACIK.LV — Roadmap

Last updated: 2026-12-06. Priorities follow CLAUDE.md §12.

## Done

- P0 audit; Firestore lead fix.
- P1 apartment model v13 (time-adjusted); house and land models.
- P2 3-step wizard with consents, the sale question, house and land fields, SEO meta, faster hero image.
- P3 Pipedrive sync, verified in production.
- P5 (part) rate limits, hidden debug endpoints, budget alert, deploy triggers anchored to `main`.

## Next

1. **Before the public launch (P5)**:
   - privacy policy reviewed and published;
   - delete the old US copy of leads (the EU database is in use since 2026-12-06);
   - retention and deletion job;
   - security headers;
   - staging service.
2. **Data (before 2026-12-31)**: migrate the refresh to the successor VZD datasets; automate the refresh
   with integrity checks and alerts.
3. **Valuation**:
   - use the condition answer;
   - house wall material;
   - cadastral value zones;
   - a separate calibration window;
   - forest inventory data for forest land.
4. **CRM**:
   - a reconciliation job for failed syncs;
   - commission (needs the owner's rate);
   - activity type choice.
5. **Performance**: a slimmer cadastre lookup to cut cold starts and memory.
6. **Brand and domain** (owner decision): pacik.lv / parcik.lv; then restrict CORS and set canonical URLs.
7. **P4 market data**: ss.com is not pursued (owner decision 2026-12-06); consider only other legal sources.
8. **P6**: admin panel (authenticated), market reports, B2B API, PACIK AI Agent.
