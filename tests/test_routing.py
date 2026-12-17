from datetime import date, timedelta

from crm_etl import rules, scoring

TODAY = date(2026, 11, 16)


def lead(**kw):
    base = {"lead_id": "L1", "lead_status": "New", "company_size": 50, "created_date": TODAY - timedelta(days=20)}
    base.update(kw)
    return base


def order(days_to_end, order_ago=400, amount=12000):
    return {"order_id": "O", "lead_id": "L1", "order_date": TODAY - timedelta(days=order_ago), "amount": amount,
            "contract_end_date": TODAY + timedelta(days=days_to_end)}


def ticket(status="Open", severity="Low"):
    return {"ticket_id": "T1", "lead_id": "L1", "opened_date": TODAY, "status": status, "severity": severity,
            "is_open": status != "Closed"}


def opp(stage="Proposal", amount=10000):
    return {"opp_id": "P1", "lead_id": "L1", "stage": stage, "amount": amount,
            "close_date": TODAY + timedelta(days=30), "is_open": stage not in ("Closed Won", "Closed Lost")}


def ctx(cfg, l=None, score=0, orders=(), opps=(), tickets=(), last=None, hot=False, ever=None):
    return {"lead": l or lead(), "score": score, "score_ever": score if ever is None else ever,
            "last_activity": last or TODAY - timedelta(days=3), "hot": hot,
            "orders": list(orders), "opps": list(opps), "tickets": list(tickets)}


def route(cfg, **kw):
    return rules.classify(ctx(cfg, **kw), cfg, TODAY)


# ---- customers
def test_escalated_ticket_overrides_everything_incl_renewal(cfg):
    r = route(cfg, orders=[order(10)], tickets=[ticket("Escalated", "High")])
    assert (r["stage"], r["team"], r["priority"]) == ("At Risk", "Service", "P1")


def test_high_open_ticket_beats_lapsed(cfg):
    r = route(cfg, orders=[order(-30)], tickets=[ticket("Open", "High")])
    assert r["team"] == "Service"


def test_closed_ticket_does_not_trigger_service(cfg):
    r = route(cfg, orders=[order(200)], tickets=[ticket("Closed", "High")])
    assert r["team"] == "Account Management"


def test_lapsed_customer_goes_to_winback(cfg):
    r = route(cfg, orders=[order(-40)])
    assert (r["stage"], r["team"], r["priority"]) == ("Lapsed Customer", "Win-back", "P2")


def test_lapsed_high_value_is_p1(cfg):
    assert route(cfg, orders=[order(-400, amount=120000)])["priority"] == "P1"


def test_renewal_window_boundaries(cfg):
    assert route(cfg, orders=[order(0)])["stage"] == "Renewal Due"
    assert route(cfg, orders=[order(90)])["stage"] == "Renewal Due"
    assert route(cfg, orders=[order(91)])["stage"] == "Active Customer"
    assert route(cfg, orders=[order(30)])["priority"] == "P1"
    assert route(cfg, orders=[order(31)])["priority"] == "P2"
    assert route(cfg, orders=[order(61)])["priority"] == "P3"


def test_renewed_customer_uses_latest_contract_end(cfg):
    old = order(-100, order_ago=465)
    new = order(265, order_ago=100)
    r = route(cfg, orders=[old, new])
    assert r["stage"] == "Active Customer"  # earlier lapse is superseded by the renewal


def test_new_customer_onboarding_then_active(cfg):
    assert route(cfg, orders=[order(330, order_ago=10)])["team"] == "Customer Success (Onboarding)"
    assert route(cfg, orders=[order(330, order_ago=61)])["stage"] == "Active Customer"


def test_medium_ticket_on_active_customer_goes_to_service_but_not_over_renewal(cfg):
    assert route(cfg, orders=[order(200)], tickets=[ticket("Open", "Medium")])["team"] == "Service"
    r = route(cfg, orders=[order(20)], tickets=[ticket("Pending", "Medium")])
    assert r["team"] == "Renewals" and "open_ticket_medium" in r["flags"]


# ---- non-customers
def test_open_opportunity_routing_and_enterprise(cfg):
    assert route(cfg, opps=[opp("Negotiation")])["priority"] == "P1"
    assert route(cfg, opps=[opp("Proposal")])["team"] == "Inside Sales"
    assert route(cfg, opps=[opp("Proposal", 80000)])["team"] == "Enterprise Sales"
    assert route(cfg, l=lead(company_size=1200), opps=[opp()])["team"] == "Enterprise Sales"


def test_disqualified_never_goes_to_sales(cfg):
    r = route(cfg, l=lead(lead_status="Disqualified"), score=90)
    assert (r["stage"], r["team"]) == ("Disqualified", "Marketing Nurture")


def test_lost_goes_to_winback(cfg):
    assert route(cfg, l=lead(lead_status="Lost"))["team"] == "Win-back"


def test_sql_threshold_is_inclusive_and_configurable(cfg):
    assert route(cfg, score=60)["stage"] == "SQL"
    assert route(cfg, score=59)["stage"] == "MQL"
    import copy
    c2 = copy.deepcopy(cfg)
    c2["thresholds"]["sql_score"] = 70
    assert rules.classify(ctx(c2, score=65), c2, TODAY)["stage"] == "MQL"  # rule change = config change only


def test_qualified_status_counts_as_sql(cfg):
    assert route(cfg, l=lead(lead_status="Qualified"), score=10)["stage"] == "SQL"


def test_mql_and_subscriber(cfg):
    assert route(cfg, score=25)["stage"] == "MQL"
    assert route(cfg, score=24)["stage"] == "Subscriber"


def test_dormant_beats_sql_status(cfg):
    r = route(cfg, l=lead(lead_status="Qualified", created_date=TODAY - timedelta(days=300)),
              score=0, last=TODAY - timedelta(days=120))
    assert (r["stage"], r["team"]) == ("Dormant", "Reactivation")


def test_hot_signal_makes_sql_p1(cfg):
    assert route(cfg, score=65, hot=True)["priority"] == "P1"
    assert route(cfg, score=65, hot=False)["priority"] == "P2"


def test_every_stage_maps_to_a_known_team(cfg):
    for s in cfg["stages"].values():
        assert s["team"] in cfg["all_teams"]


# ---- scoring
def test_scoring_recency_and_caps(cfg):
    a = lambda t, d: {"activity_type": t, "activity_date": TODAY - timedelta(days=d)}
    s_new, last, hot = scoring.score_lead([a("demo_request", 5)], TODAY, cfg)
    s_old, _, hot_old = scoring.score_lead([a("demo_request", 200)], TODAY, cfg)
    assert s_new == 30 and hot and s_old == 3 and not hot_old and last == TODAY - timedelta(days=5)
    many_visits, _, _ = scoring.score_lead([a("web_visit", 1)] * 50, TODAY, cfg)
    assert many_visits == 10  # low-signal types are capped
    assert scoring.score_lead([a("demo_request", 1)] * 10, TODAY, cfg)[0] == 100  # max score
