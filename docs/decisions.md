# Decisions, assumptions and trade-offs

## Data quality findings (and what I did)

| Finding | Count | Handling |
|---|---|---|
| Leads with **no email** (anonymous web visitors `L8000-L8004`) | 5 | Quarantined (`missing email`): no way to match a person or contact them. Their 5 activities are quarantined too, with reason `parent lead quarantined`. |
| Leads with **malformed email** (`a@b`, `x y@z.com`, `john.doe@@mail.com`, no `@`) | 4 | Quarantined (`invalid email format`). Not guessed or repaired. |
| **Duplicate leads**: same person, email in different case/padding (`L0xxx` vs `L9xxx`) | 10 pairs | Merged on lower-cased, trimmed email. Earliest-created record survives; blank fields are back-filled from the duplicate. All source ids go in `lead_merge_map` and the survivor's `dq_flags`. |
| Child rows pointing at the duplicate id | 20 activities | Re-pointed to the survivor via the merge map (`fact_activity.source_lead_id` keeps the original). |
| **Orphan** child rows (lead ids `L7771-L7776` not in leads) | 6 activities, 2 orders, 1 ticket | Quarantined as `orphan`. Notably the 2 orders would otherwise add $18,000 of revenue from customers that do not exist. |
| **Repeated activity rows** (same `activity_id`) | 6 | First kept, repeats quarantined (`duplicate activity_id`). |
| **Future-dated activities** (after the as-of date; all `demo_request`) | 4 | Quarantined. They are scheduled intents, not things that happened, and would inflate scores. |
| Mixed date formats (`ISO`, `DD/MM/YYYY`, `DD-Mon-YYYY`) | many | Parsed to ISO; unparseable dates would be quarantined (none occurred). |
| Amounts as `$60,000` | ~20 | Parsed to numbers. |
| Placeholder phone `12345`, blank phones | 66 / 82 | Phone nulled and flagged `phone_invalid_nulled`; not fatal because email is the identity key. |
| Country spellings (`india`, `IN`, `US`, `USA`, `UK`, `UAE` ...) | many | Mapped to one canonical name. |
| Status casing (`NEW`, `new`...) | many | Title-cased and validated against the known set. |
| Activity dated **before** the lead's `created_date` | 64 | Kept. Likely created-date reflects CRM entry, not first touch. Worth asking. |

Every input row is accounted for: the pipeline asserts `input rows = kept + merged + quarantined` per table, and logs each count. Result for the sample run: 259 leads in → 240 leads out (10 merged, 9 quarantined).

## Key design decisions

* **Customer = ≥1 valid order**, per the data dictionary. A lead with status "Converted" but no valid order is flagged `status_converted_but_no_order` and treated as a prospect (none remain in the sample after dedupe and orphan handling).
* **Renewals use the latest contract end across orders.** Four customers have a prior-year order and a renewal order; they are correctly *not* lapsed.
* **Rules live in `config/rules.json`.** Changing SQL 60 → 70 is a config edit (see `docs/operations.md`).
* **Lifecycle precedence** is explicit and ordered in `rules.py`; every row stores a `rule_id` and a plain-English `reason`.
* **Stdlib only (csv + sqlite3).** Zero install friction for reviewers; pytest is the only dev dependency.
* **Snapshots by as-of date** make stage movement over time possible (stretch goal), at no extra cost.

## Trade-offs

* Dedupe is by exact normalised email only. Fuzzy name/company matching would catch more but risks merging different people; I preferred precision.
* Status `Qualified` is trusted as SQL evidence; it ages, so Dormant overrides it.
* Disqualified goes to Marketing Nurture as "nurture-only". If legal requires full suppression, add a "Suppressed" team in config.
* The score is a hand-set heuristic. With conversion outcomes I would fit weights (e.g. logistic regression on Closed Won).
* SQLite is enough for 250 leads; for production use a real warehouse with the same schema.

## Not done / with more time

* Incremental loading (only changed records); the full-refresh design is simple and idempotent but not incremental.
* Queue diffing (leads that entered/left a queue since yesterday) and SLA ageing.
* Data-contract checks (schema drift detection) on the extracts, and alerting hooks.
* Fuzzy dedupe suggestions routed to a human review queue instead of auto-merging.
* Owner assignment: the `owner` column is passed through but not used for routing; reps are not reassigned.
