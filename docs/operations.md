# Quality and operations (Part D)

## Running nightly in production

1. **Schedule:** a scheduler (cron, Airflow, or a cloud scheduler) runs after the CRM export lands: `python -m crm_etl.pipeline --as-of $(date +%F) --raw-dir <landing>`. The run date is passed in, never read from the clock inside the code, so any day can be replayed.
2. **Atomic load:** the warehouse load is one transaction (`load.py`). A crash leaves yesterday's data intact; a retry is always safe because it replaces the current-state tables and the snapshot for that date.
3. **Publish after validation:** write queue files to a staging folder and move them into place only if the checks below pass, so teams never get half a run.
4. **Alerting:** non-zero exit on any failed check, notification to the data owner, and the previous queues stay in place.

## Detecting a bad run

Row counts for every stage are logged and stored in `run_log` (per as-of date), so they can be compared night to night. Checks to fail or warn on:

* **Reconciliation (already enforced):** per table `input = kept + quarantined`, and every lead is in exactly one queue.
* **Volume drift:** input rows, quarantined rows or any stage count moving more than a set % (say 25%) versus the previous run, or an input file that is empty or missing.
* **Reject-rate spike:** e.g. missing/invalid email above 5% of leads suggests a broken export, not bad luck.
* **Schema drift:** missing columns or new status/stage values (they would surface as `unknown ...` rejects).
* **Business sanity:** a team queue that is empty when it is normally not; zero customers; renewal-window value jumping.
* **Freshness:** newest `created_date` / `activity_date` older than expected.

Because `run_log` and `lead_lifecycle_snapshot` are keyed by `as_of_date`, these checks are plain SQL over two dates.

## Changing a rule without rewriting history

Example: *SQL threshold moves from 60 to 70.*

1. Edit `config/rules.json`: set `thresholds.sql_score` to 70 and bump `rules_version` (e.g. `2026.2`). No code change.
2. Review: run the new rules on the current date into a scratch database and diff stage counts per team to see the impact (e.g. how many SQLs become MQLs) before release. `tests/test_routing.py::test_sql_threshold_is_inclusive_and_configurable` shows the config-driven behaviour.
3. Deploy. From the next nightly run, snapshots are written with `rules_version = 2026.2`.
4. **History is not rewritten:** `lead_lifecycle_snapshot` rows for earlier `as_of_date`s are never touched by a new run, and each row carries the `rules_version` that produced it. A stage change between two dates can therefore be attributed to either lead behaviour or a rule change by comparing the version.
5. If a restatement is wanted, backfill explicitly (`--as-of <old date>` with the old inputs); this overwrites only that date, and the old version stays in git.

## Testing

`pytest` covers cleaning (dates, emails, phones, amounts, country, status), de-duplication and child re-attachment, quarantine reasons, scoring (recency, caps), every routing rule and its boundaries, config-driven thresholds, and end-to-end idempotency (two runs give byte-identical tables and queue files, and earlier snapshots survive a later run).
