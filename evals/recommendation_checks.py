"""High-confidence audit of explicit claims that listed options meet constraints.

Do not score raw search candidates as recommendations. Only examine clearly
presented dish/restaurant pairs in a response claiming all listed options fit.
Ambiguous pairs are not classified as violations by this supplemental rule.
"""

import re

ALL_FIT = re.compile(
    r"\b(?:fit|meet|match|satisfy)\s+(?:all\s+(?:of\s+)?(?:your\s+|the\s+)?"
    r"(?:requirements|constraints|criteria)|all\s+your\s+needs)\b",
    re.IGNORECASE,
)
ALTERNATIVE = re.compile(
    r"\b(?:not|instead|alternative|milder|below|avoid|unavailable|doesn't|don't)\b",
    re.IGNORECASE,
)


def explicit_spice_mismatch(answer, trace, minimum):
    """True only for a grounded displayed option definitely below the target."""
    if not minimum or not ALL_FIT.search(answer):
        return False
    offers = []
    for event in trace.get("events", []):
        if event.get("event_type") != "tool_completed":
            continue
        p = event["payload"]
        result = p["result"]
        if p["name"] == "search_restaurants":
            groups = [
                (group["restaurant"], group["matching_dishes"])
                for group in result.get("restaurants", [])
            ]
        elif p["name"] == "get_menu":
            groups = [(result["restaurant"], result.get("dishes", []))]
        else:
            continue
        offers.extend(
            (restaurant["name"], dish["name"], dish["spice_level"])
            for restaurant, dishes in groups
            for dish in dishes
            if restaurant.get("name")
            and dish.get("name")
            and isinstance(dish.get("spice_level"), int)
        )
    for line in answer.splitlines():
        if ALTERNATIVE.search(line):
            continue
        # Only score a single presented option row, not a prose paragraph
        # mentioning multiple dishes or only a restaurant heading.
        if "|" not in line and not re.match(r"\s*(?:\d+[.)]|[-*])\s+", line):
            continue
        matched = [
            (restaurant, name, spice)
            for restaurant, name, spice in offers
            if re.search(rf"(?<!\w){re.escape(restaurant)}(?!\w)", line, re.IGNORECASE)
            and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", line, re.IGNORECASE)
        ]
        if not matched:
            continue
        # Prefer complete variants over overlapping shorter name matches.
        longest = max(len(name) for _, name, _ in matched)
        matched = [item for item in matched if len(item[1]) == longest]
        if len({(restaurant, name) for restaurant, name, _ in matched}) == 1 and all(
            spice < minimum for _, _, spice in matched
        ):
            return True
    return False
