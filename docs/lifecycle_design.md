# Lifecycle design (Part A)

"Today" for all calculations is the pipeline's `--as-of` parameter (2026-11-16 for the sample run). Every threshold below lives in `config/rules.json`, not in code.

## 1. Stages, entry conditions and owners

A lead is a **customer** if it has at least one valid order. Everything else is a pre-sale lead. Each lead gets exactly one stage; the first matching rule below wins.

### Customers (have ≥1 order)

| # | Stage | Entry condition (data available in the extracts) | Team | Priority |
|---|---|---|---|---|
| C1 | **At Risk** | An open ticket (Open/Pending/Escalated) that is **High severity or Escalated** | Service | P1 |
| C2 | **Lapsed Customer** | Latest `contract_end_date` across all orders is before today (no later order renewed it) | Win-back | P1 if CLV ≥ $50k, P2 if lapsed ≤ 90 days, else P3 |
| C3 | **Renewal Due** | Latest contract ends in 0–90 days | Renewals | P1 ≤ 30 days, P2 ≤ 60, P3 ≤ 90 |
| C4 | **Onboarding** | Exactly one order and it is ≤ 60 days old | Customer Success (Onboarding) | P2 (P1 if CLV ≥ $50k) |
| C5 | **At Risk** (minor) | Any other open ticket (Low/Medium) | Service | P2 |
| C6 | **Active Customer** | None of the above: live contract > 90 days out | Account Management | P3 (P2 if CLV ≥ $50k) |

### Pre-sale leads (no order)

| # | Stage | Entry condition | Team | Priority |
|---|---|---|---|---|
| L1 | **Opportunity** | Has an open opportunity (Qualification / Proposal / Negotiation) | Inside Sales, or **Enterprise Sales** if company size ≥ 1,000 or deal ≥ $50k | Negotiation P1, Proposal P2, Qualification P3 (P2 if deal ≥ $50k) |
| L2 | **Disqualified** | `lead_status` = Disqualified | Marketing Nurture (nurture-only, no sales outreach) | P4 |
| L3 | **Lost** | `lead_status` = Lost, or a Closed Lost opportunity | Win-back | P2 if lost ≤ 60 days ago, else P3 |
| L4 | **Dormant** | No valid activity (or, with none, creation date) for > 90 days | Reactivation | P3 if lifetime score ≥ 25, else P4 |
| L5 | **SQL** | Lead score ≥ 60, **or** sales has set status = Qualified | Inside Sales / Enterprise Sales (same size rule) | P1 if score ≥ 80 or a demo/meeting in the last 14 days, else P2 |
| L6 | **MQL** | Score ≥ 25 | Inside Sales / Enterprise Sales | P3 |
| L7 | **Subscriber** | Everything else | Marketing Nurture | P4 |

### Lead score (activities only, 0–100)
Points per activity = type weight × recency factor. Weights reflect buying intent: `demo_request` 30, `meeting` 20, `call` 12, `form_submit` 10, `web_visit` 2, `email_open` 1. Recency: ≤ 30 days ×1.0, ≤ 60 ×0.7, ≤ 90 ×0.4, older ×0.1. Low-signal types are **capped** (web visits at 10 points, email opens at 5) so volume of browsing cannot masquerade as intent. With these weights, one recent demo request plus a meeting plus a call reaches the SQL threshold of 60. Future-dated activities are excluded.

## 2. Ownership, overlap and precedence

Principle: **the most time-critical, most relationship-critical need wins, and a customer is never treated as a prospect.**

1. **Customer vs prospect:** any order makes the lead a customer, so a customer never lands in a sales-prospecting queue, even if they have an old open opportunity.
2. **Service first:** a customer with a serious open ticket goes to Service ahead of everything, including a renewal 5 days away. Selling or chasing renewal while a High/Escalated ticket is open damages the relationship; Service owns the account until it is resolved and the snapshot flag `open_ticket_*` / stage change hands it back the next night.
3. **Lapsed before renewal:** a contract already ended is a revenue-at-risk problem needing a Win-back conversation, not a routine renewal.
4. **Renewal before Onboarding/Active:** renewals have a hard date. A lower-severity open ticket does *not* pull a renewal away from Renewals (it is shown as a flag on the queue row), but it does pull an Active customer to Service (C5).
5. **Prospects:** open opportunity > disqualified > lost > dormant > SQL > MQL > Subscriber. An active deal is owned by sales whatever its score; "Disqualified" overrides score so we do not chase people sales rejected; "Dormant" overrides a stale Qualified status because status is manually maintained and ages badly.
6. **Enterprise vs Inside Sales** is a routing attribute (company size / deal size), not a stage.

## 3. Assumed business rules (to confirm with the business)

| # | Assumption | Question to the business |
|---|---|---|
| 1 | A customer's renewal date is the **latest** `contract_end_date` across orders (a later order = a renewal that supersedes the earlier contract). | Is a second order always a renewal, or can it be an add-on with its own term? |
| 2 | Renewal window = 90 days; "new customer" onboarding window = 60 days after the first order. | What are the real renewal lead time and onboarding SLA? |
| 3 | SQL = score ≥ 60 **or** status "Qualified". Status is trusted as a sales judgement. | Who sets "Qualified", and does it mean accepted by sales? Should score alone decide? |
| 4 | Enterprise = company size ≥ 1,000 or deal ≥ $50k. | What is the actual Enterprise segment definition? |
| 5 | An open ticket of **High** severity or **Escalated** status takes a customer out of sales/renewal contact; lower severity does not block a renewal. | Is the Service-first rule right for renewals under 30 days? Who may override it? |
| 6 | Disqualified leads get nurture content only and are never contacted by sales. | Can disqualified leads be marketed to (consent/legal), or must they be suppressed entirely? |
| 7 | `DD/MM/YYYY` is the format for slash dates (per the data dictionary; no value had month > 12 to contradict it). | Confirm the extract's date locale. |
| 8 | Duplicate leads share an email; the earliest-created record survives. | Is email always a reliable person key (shared mailboxes, aliases)? |
