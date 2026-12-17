-- Part C analytics. Run against warehouse/crm.db (SQLite). All queries use v_lead_current,
-- i.e. the latest as_of_date snapshot (2026-11-16 for the sample run).
-- Results are in sql/analytics_results.md (regenerate: python scripts/run_analytics.py).

-- name: Q1 Leads per lifecycle stage
SELECT s.stage, COUNT(*) AS leads
FROM v_lead_current s
JOIN stage_dim d USING (stage)
GROUP BY s.stage
ORDER BY leads DESC;

-- name: Q2 Workload per team and priority
SELECT team,
       SUM(priority = 'P1') AS p1, SUM(priority = 'P2') AS p2,
       SUM(priority = 'P3') AS p3, SUM(priority = 'P4') AS p4,
       COUNT(*) AS total
FROM v_lead_current
GROUP BY team
ORDER BY total DESC;

-- name: Q3 Customer lifetime value in the renewal window (contract ends within 90 days, not yet lapsed)
-- Window membership is independent of routing, so customers pulled to Service by a severe ticket are
-- still counted in the window and shown separately.
SELECT COUNT(*)                                   AS customers_in_window,
       ROUND(SUM(clv), 0)                         AS clv_in_window,
       ROUND(SUM(CASE WHEN team = 'Renewals' THEN clv ELSE 0 END), 0) AS clv_owned_by_renewals,
       ROUND(SUM(CASE WHEN team = 'Service'  THEN clv ELSE 0 END), 0) AS clv_held_by_service
FROM v_lead_current
WHERE in_renewal_window = 1;

-- name: Q4 Lead source ranked by share of SQL-or-better leads
-- SQL-or-better = SQL, Opportunity and every customer stage (see stage_dim.is_sql_or_better).
SELECT l.source,
       COUNT(*)                                            AS leads,
       SUM(d.is_sql_or_better)                             AS sql_or_better,
       ROUND(100.0 * SUM(d.is_sql_or_better) / COUNT(*), 1) AS pct_sql_or_better
FROM v_lead_current l
JOIN stage_dim d USING (stage)
GROUP BY l.source
ORDER BY pct_sql_or_better DESC, leads DESC;

-- name: Q5 Customers with a high-severity open ticket, ranked by value
-- "Open" = status Open, Pending or Escalated (anything but Closed).
SELECT c.lead_id, c.company, c.email, ROUND(c.clv, 0) AS clv, c.stage, c.team,
       t.ticket_id, t.status AS ticket_status, t.severity, t.opened_date
FROM v_lead_current c
JOIN fact_ticket t ON t.lead_id = c.lead_id
WHERE c.is_customer = 1 AND t.is_open = 1 AND t.severity = 'High'
ORDER BY c.clv DESC, t.opened_date;
