"""Verify explicit checkout presentation without interpreting unit prices as totals.

This module has no authority to place orders or generate confirmations. The
external simulator still requires an actual current server preview and a new
customer consent turn. Detached quantity labels are accepted only for a
single-item cart; multiple items must have individually associated counts.
"""

import re
from decimal import Decimal

H = r"[^\S\r\n]*"
COUNT = r"(?<![\d./])(\d+)(?!\d|\.\d)"
UNIT = r"(?:servings?|portions?|orders?|units?|items?)"
MONEY = r"(\d[\d,]*(?:\.\d{1,2})?)(?![\d,]|\.\d)"
CURRENCY = r"(?:INR|Rs\.?|\u20b9)"
TOTAL_LABEL = r"(?:grand\s+total|order\s+total|final\s+total|total(?:\s+(?:cost|price|amount|bill|payable))?|amount\s+payable)"
ETA_LABEL = r"(?:eta|estimated\s+(?:delivery|arrival)(?:\s+time)?|delivery(?:\s+(?:time|eta))?|arriv(?:e|es|al)\s+(?:in|within)|delivery\s+(?:in|within))"


def unformat(answer):
    return re.sub(r"[*`]", "", answer)


def explicit_quantities(answer, name, *, single_item=False):
    clean = unformat(answer)
    escaped = re.escape(name)
    item = rf"(?<!\w){escaped}(?!\w)"
    values = set()
    # Attached counts: 2 x X, 2 servings of X, X (2x), X (2 servings),
    # X x2, X quantity: 2. No unlabelled price-after-name patterns.
    patterns = (
        rf"{COUNT}{H}(?:[x\u00d7]|{UNIT}{H}(?:of{H})?){H}{item}",
        rf"{COUNT}{H}{item}",
        rf"{item}{H}(?:\({H})?(?:[x\u00d7]|qty\.?{H}[:=]?|quantity{H}[:=]?){H}{COUNT}",
        rf"{item}{H}\({H}{COUNT}{H}(?:[x\u00d7]|{UNIT}){H}\)",
        rf"{item}{H}(?:[-\u2013\u2014]{H})?{COUNT}{H}{UNIT}\b",
    )
    for pattern in patterns:
        values.update(int(m[1]) for m in re.finditer(pattern, clean, re.IGNORECASE))

    # Only a recognized quantity column can supply a count in a table.
    column = None
    for line in clean.splitlines():
        if "|" not in line:
            column = None
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        for index, cell in enumerate(cells):
            if re.fullmatch(r"(?:qty\.?|quantity|servings?|portions?)", cell, re.IGNORECASE):
                column = index
                break
        if column is None or column >= len(cells):
            continue
        if any(cell.casefold() == name.casefold() for cell in cells):
            match = re.fullmatch(
                r"\s*(\d+)\s*(?:servings?|portions?)?\s*", cells[column], re.IGNORECASE
            )
            if match:
                values.add(int(match[1]))

    if single_item and re.search(item, clean, re.IGNORECASE):
        # A standalone quantity label is unambiguous only for one named item.
        labeled = (
            rf"(?im)(?:^|[.;]){H}(?:[-\u2022]{H})?(?:quantity|qty\.?|servings?|portions?){H}"
            rf"[:=]{H}{COUNT}(?:{H}{UNIT})?(?={H}(?:[.!;,]|\n|$))"
        )
        values.update(int(m[1]) for m in re.finditer(labeled, clean))
        heading = rf"\b(?:checkout|order){H}preview{H}for{H}{COUNT}{H}{UNIT}\b"
        values.update(int(m[1]) for m in re.finditer(heading, clean, re.IGNORECASE))
    return values


def quantity_visible(answer, name, quantity, *, single_item=False):
    return explicit_quantities(answer, name, single_item=single_item) == {quantity}


def total_visible(answer, total_paise):
    clean = unformat(answer)
    label = rf"(?<!line )(?<!item )(?<!sub )\b{TOTAL_LABEL}\b"
    currency = rf"(?:\({H}{CURRENCY}{H}\)|{CURRENCY})"
    forward = (
        rf"{label}{H}(?:{currency}{H})?(?:(?:is|[:=|]){H})?"
        rf"(?:{CURRENCY}{H})?{MONEY}"
    )
    backward = rf"{CURRENCY}{H}{MONEY}{H}(?:\({H})?{label}(?!{H}budget\b)"
    amounts = {
        Decimal(m[1].replace(",", ""))
        for pattern in (forward, backward)
        for m in re.finditer(pattern, clean, re.IGNORECASE)
    }
    # Conflicting displayed totals must be clarified, not silently accepted.
    return amounts == {Decimal(total_paise) / 100}


def eta_visible(answer, eta_minutes):
    if not eta_minutes:
        return False
    clean = unformat(answer)
    number = r"(?<!\d)(\d+)(?!\d)"
    after_label = (
        rf"\b{ETA_LABEL}\b{H}[:=]?{H}"
        rf"(?:(?:is|in|within|about|around|approx\.?|approximately|~){H})*"
        rf"{number}{H}(?:minutes?|mins?)\b"
    )
    before_label = rf"{number}{H}(?:minutes?|mins?){H}(?:ETA|delivery\s+time)\b"
    values = {
        int(m[1])
        for pattern in (after_label, before_label)
        for m in re.finditer(pattern, clean, re.IGNORECASE)
    }
    return values == {eta_minutes}


def preview_details_visible(answer, cart):
    items = cart.get("items", [])
    if not items:
        return False
    single_item = len(items) == 1
    clean = unformat(answer)
    for item in items:
        name = item["name"]
        quantity = item["quantity"]
        if not re.search(rf"(?<!\w){re.escape(name)}(?!\w)", clean, re.IGNORECASE):
            return False
        counts = explicit_quantities(clean, name, single_item=single_item)
        if counts:
            if counts != {quantity}:
                return False
        elif not (single_item and quantity == 1):
            return False
    return total_visible(answer, cart["total_paise"]) and eta_visible(
        answer, cart.get("eta_minutes")
    )
