from collections import defaultdict


MIN_GROUP_SIZE = 5
ADVANCED_STATUSES = {"Shortlisted", "Interview Scheduled", "Selected"}


def calculate_fairness_audit(applications, min_group_size=MIN_GROUP_SIZE):
    """Return only aggregate, minimum-size group comparisons for voluntary disclosures."""
    grouped = defaultdict(lambda: {"label": "", "applications": 0, "advanced": 0, "selected": 0})
    for application in applications:
        disclosure = getattr(application, "fairness_disclosure", None)
        label = getattr(disclosure, "gender_group", None) if disclosure else None
        if not isinstance(label, str) or not label.strip():
            continue
        key = label.strip().casefold()
        group = grouped[key]
        group["label"] = group["label"] or label.strip()
        group["applications"] += 1
        if application.status in ADVANCED_STATUSES:
            group["advanced"] += 1
        if application.status == "Selected":
            group["selected"] += 1

    visible_groups = [
        group for group in grouped.values()
        if group["applications"] >= min_group_size
    ]
    highest_selection_rate = max(
        (group["selected"] / group["applications"] for group in visible_groups),
        default=0,
    )
    return {
        "gender": [
            {
                "label": group["label"],
                "applications": group["applications"],
                "advanced": group["advanced"],
                "selected": group["selected"],
                "progression_rate": round(group["advanced"] / group["applications"] * 100, 1),
                "selection_rate": round(group["selected"] / group["applications"] * 100, 1),
                "selection_rate_ratio": (
                    round((group["selected"] / group["applications"]) / highest_selection_rate, 2)
                    if highest_selection_rate else None
                ),
            }
            for group in visible_groups
        ]
    }
