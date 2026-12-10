# NileTel demo dataset

`sample_data_niletel/` is a drop-in replacement dataset: CloudDesk demoing as the support desk
of NileTel, a fictional Egyptian telecom (mobile, home fiber, business). It is selected with an
environment variable - the original `sample_data/` is untouched and the test suite still runs
against it.

## Use it

```bash
export SAMPLE_DATA_DIR=sample_data_niletel   # add to .env for the demo
export COMPANY_NAME=NileTel                  # the name the assistant gives when asked
rm -f data/support.db
python scripts/seed.py
```

## Contents

- 100 Egyptian customers, 100 subscriptions, 15 workspaces
- 120 Arabic tickets (NT-3001 to NT-3120) across email/chat/web channels
- 28 knowledge-base articles under `knowledge_base/` (billing, router, speed, outage, porting...)
- 10 NileTel products (Mobile Start/Plus/Max, Fiber 50/100/200, business bundles)
- 6 incidents, 15 previous resolutions (read by the knowledge specialist at runtime)
- `niletel-company-records.txt`: a company dossier, demo reference material only (not seeded)

## Normalized columns (and why)

Two columns are constrained by database CHECK constraints and the knowledge-base loader, so the
telecom values are mapped onto the repo's enums at the data level. Everything else is verbatim.

- `plan` on customers and subscriptions must be one of `free | pro | business | enterprise`:
  mobile-start → free; mobile-plus, mobile-max, fiber-50 → pro; fiber-100 → business;
  fiber-200, business-pro → enterprise. The real NileTel plan names stay in `products.json`.
- knowledge-base and previous-resolution `category` must be one of the ten platform categories:
  billing/payment/plan_change → billing; account/cancellation/porting → account;
  security → security; everything network-side (router, speed, outage, mobile, installation,
  roaming, business, escalation) → other.

Extending the Category/Plan enums themselves to telecom values is a deliberate follow-up: it
touches schema.sql, the classification rules, the evaluation set and the frontend types, so it
is kept out of this data-only patch.
