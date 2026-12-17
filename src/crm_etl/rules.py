"""Lifecycle classification + routing. One stage, one team, one priority, one readable reason per lead.

Precedence (first match wins) is the order of the checks below, and is documented in
docs/lifecycle_design.md. All thresholds come from config/rules.json.
"""
from datetime import timedelta


def _money(x):
    return "${:,.0f}".format(x)


def customer_facts(orders, today):
    """Summarise a customer's orders. A lead with >=1 order is a customer."""
    if not orders:
        return None
    latest_end = max(o["contract_end_date"] for o in orders)
    first_order = min(o["order_date"] for o in orders)
    return {
        "clv": sum(o["amount"] for o in orders),
        "order_count": len(orders),
        "first_order_date": first_order,
        "latest_contract_end": latest_end,
        "days_to_contract_end": (latest_end - today).days,  # negative = lapsed
    }


def _enterprise(lead, deal_amount, cfg):
    r = cfg["routing"]
    size = lead.get("company_size") or 0
    return size >= r["enterprise_company_size"] or (deal_amount or 0) >= r["enterprise_deal_amount"]


def _sales_team(lead, deal_amount, cfg):
    return "Enterprise Sales" if _enterprise(lead, deal_amount, cfg) else "Inside Sales"


def classify(ctx, cfg, today):
    """ctx keys: lead (dict), score, last_activity, hot, orders, opps, tickets.
    Returns dict(stage, team, priority, reason, rule_id, flags)."""
    lead, score = ctx["lead"], ctx["score"]
    w, th, rt = cfg["windows"], cfg["thresholds"], cfg["routing"]
    stages = cfg["stages"]
    flags = []
    cust = customer_facts(ctx["orders"], today)
    open_tix = [t for t in ctx["tickets"] if t["is_open"]]
    sev_tix = [t for t in open_tix if t["severity"] == "High" or t["status"] == "Escalated"]
    open_opps = [o for o in ctx["opps"] if o["is_open"]]
    lost_opps = sorted([o for o in ctx["opps"] if o["stage"] == "Closed Lost"], key=lambda o: o["close_date"])

    def out(stage, priority, reason, rule_id, team=None):
        return {"stage": stage, "team": team or stages[stage]["team"], "priority": priority,
                "reason": reason, "rule_id": rule_id, "flags": flags}

    # ---------------- Customer branch (>= 1 order) ----------------
    if cust:
        d = cust["days_to_contract_end"]
        clv = cust["clv"]
        hv = clv >= rt["high_value_clv"]
        if open_tix and not sev_tix:
            flags.append("open_ticket_%s" % open_tix[0]["severity"].lower())
        if sev_tix:  # C1: a customer waiting on a serious issue must not get sales contact
            t = sev_tix[0]
            return out("At Risk", "P1",
                       "Open %s-severity ticket %s (%s since %s); customer value %s. Resolve before any sales/renewal contact."
                       % (t["severity"].lower(), t["ticket_id"], t["status"].lower(), t["opened_date"], _money(clv)),
                       "C1_severe_open_ticket")
        if d < 0:  # C2: contract has ended, no later order
            ago = -d
            pr = "P1" if hv else ("P2" if ago <= w["lapsed_recent_days"] else "P3")
            return out("Lapsed Customer", pr,
                       "Contract ended %s days ago (%s) with no renewal; lifetime value %s."
                       % (ago, cust["latest_contract_end"], _money(clv)), "C2_lapsed")
        if d <= w["renewal_window_days"]:  # C3
            pr = "P1" if d <= w["renewal_p1_days"] else ("P2" if d <= w["renewal_p2_days"] else "P3")
            return out("Renewal Due", pr,
                       "Contract ends in %s days (%s); lifetime value %s." % (d, cust["latest_contract_end"], _money(clv)),
                       "C3_renewal_window")
        age_first = (today - cust["first_order_date"]).days
        if cust["order_count"] == 1 and age_first <= w["onboarding_days"]:  # C4: brand-new customer
            return out("Onboarding", "P1" if hv else "P2",
                       "First order %s days ago (%s); in onboarding window of %s days; value %s."
                       % (age_first, cust["first_order_date"], w["onboarding_days"], _money(clv)), "C4_onboarding")
        if open_tix:  # C5: any other open ticket -> support first
            t = open_tix[0]
            return out("At Risk", "P2",
                       "Open %s-severity ticket %s (%s); hold upsell until resolved." % (t["severity"].lower(), t["ticket_id"], t["status"].lower()),
                       "C5_open_ticket")
        return out("Active Customer", "P2" if hv else "P3",
                   "Active contract to %s (%s days left); lifetime value %s." % (cust["latest_contract_end"], d, _money(clv)),
                   "C6_active")

    # ---------------- Non-customer branch ----------------
    if lead["lead_status"] == "Converted":
        flags.append("status_converted_but_no_order")

    # L1: open opportunity
    if open_opps:
        o = sorted(open_opps, key=lambda x: -x["amount"])[0]
        pr = {"Negotiation": "P1", "Proposal": "P2", "Qualification": "P3"}[o["stage"]]
        if o["stage"] == "Qualification" and o["amount"] >= rt["enterprise_deal_amount"]:
            pr = "P2"
        return out("Opportunity", pr,
                   "Open opportunity %s in %s, %s, expected close %s." % (o["opp_id"], o["stage"], _money(o["amount"]), o["close_date"]),
                   "L1_open_opportunity", team=_sales_team(lead, o["amount"], cfg))

    # L2: explicitly disqualified by sales
    if lead["lead_status"] == "Disqualified":
        return out("Disqualified", "P4", "Lead status is Disqualified; nurture-only, no sales outreach.", "L2_disqualified")

    # L3: lost (status Lost or a closed-lost opportunity)
    if lead["lead_status"] == "Lost" or lost_opps:
        if lost_opps:
            ago = (today - lost_opps[-1]["close_date"]).days
            pr = "P2" if ago <= w["lost_recent_days"] else "P3"
            why = "Deal %s closed lost %s days ago (%s)." % (lost_opps[-1]["opp_id"], ago, _money(lost_opps[-1]["amount"]))
        else:
            pr, why = "P3", "Lead status is Lost."
        return out("Lost", pr, why + " Win-back candidate.", "L3_lost")

    # L4: dormant -- old lead with no engagement in the dormant window
    ref = ctx["last_activity"] or lead["created_date"]
    idle = (today - ref).days
    if idle > w["dormant_days"]:
        prior = ctx["score_ever"] >= th["mql_score"]
        return out("Dormant", "P3" if prior else "P4",
                   "No engagement for %s days (last: %s)%s." % (idle, ref, "; strong history, worth a re-engagement attempt" if prior else ""),
                   "L4_dormant")

    # L5: SQL -- score threshold, or sales has marked it Qualified
    hot_reason = None
    if score >= th["sql_score"]:
        hot_reason = "score %s >= %s" % (score, th["sql_score"])
    elif th["status_qualified_counts_as_sql"] and lead["lead_status"] == "Qualified":
        hot_reason = "sales status is Qualified (score %s)" % score
    if hot_reason:
        pr = "P1" if (score >= th["sql_hot_score"] or ctx["hot"]) else "P2"
        if ctx["hot"]:
            hot_reason += "; demo/meeting in last %s days" % th["hot_signal_days"]
        return out("SQL", pr, "Sales-qualified: %s." % hot_reason, "L5_sql", team=_sales_team(lead, None, cfg))

    # L6: MQL
    if score >= th["mql_score"]:
        return out("MQL", "P3", "Marketing-qualified: score %s >= %s, below SQL threshold %s." % (score, th["mql_score"], th["sql_score"]),
                   "L6_mql", team=_sales_team(lead, None, cfg))

    # L7: Subscriber (everything else that is recent enough)
    return out("Subscriber", "P4", "Low engagement (score %s < %s); keep in nurture." % (score, th["mql_score"]), "L7_subscriber")
