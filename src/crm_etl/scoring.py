"""Lead score from activity data: intent-weighted, recency-decayed, capped per low-signal type."""
from collections import defaultdict


def recency_factor(age_days, bands):
    for b in bands:
        if age_days <= b["max_age_days"]:
            return b["factor"]
    return bands[-1]["factor"]


def score_lead(activities, today, cfg, decay=True):
    """activities: iterable of dicts with activity_type, activity_date (already <= today).
    Returns (score:int, last_activity_date or None, hot_signal_recent:bool).
    decay=False gives the lifetime (un-decayed) score, used to judge past engagement of dormant leads."""
    sc = cfg["scoring"]
    per_type = defaultdict(float)
    last = None
    hot = False
    for a in activities:
        age = (today - a["activity_date"]).days
        per_type[a["activity_type"]] += sc["weights"].get(a["activity_type"], 0) * (recency_factor(age, sc["recency"]) if decay else 1.0)
        if last is None or a["activity_date"] > last:
            last = a["activity_date"]
        if (a["activity_type"] in cfg["thresholds"]["hot_signal_types"]
                and age <= cfg["thresholds"]["hot_signal_days"]):
            hot = True
    total = 0.0
    for t, pts in per_type.items():
        cap = sc["type_caps"].get(t)
        total += min(pts, cap) if cap is not None else pts
    return int(min(round(total), sc["max_score"])), last, hot
