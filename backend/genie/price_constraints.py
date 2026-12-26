"""Trusted monetary comparisons, separate from authorization to spend."""

import re
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

PRICE_FIELDS = (
    "min_total_paise",
    "max_total_paise",
    "min_unit_paise",
    "max_unit_paise",
)
MAX_PAISE = 2_147_483_600

# Require explicit currency on at least one amount. Do not mistake time,
# ratings, or quantities for prices. A price can be stated on either side.
CURRENCY = r"(?:₹|inr\b|rs\b\.?|rupees?\b)"
AMOUNT = r"\d+(?:,\d+)*(?:\.\d{1,2})?(?![\d.,]\d|\d)"
SUFFIX = r"(?:\s*(?P<scope>each|per\s+(?:dish|item|portion|person)))?\b"


def amount(name):
    return (
        rf"(?P<{name}_prefix>{CURRENCY})?\s*"
        rf"(?P<{name}>{AMOUNT})\s*(?P<{name}_suffix>{CURRENCY})?"
    )


RANGE = re.compile(
    rf"\b(?:between|from)\s+{amount('low')}\s+(?:and|to)\s+{amount('high')}{SUFFIX}",
    re.I,
)
SINGLE = re.compile(
    r"\b(?P<operator>exactly|equal to|precisely|around|about|approximately|"
    r"roughly|at least|no less than|not less than|more than|above|over|under|below|less than|"
    r"at most|up to|no more than|not more than|not over|not above)\s+"
    + amount("value") + SUFFIX,
    re.I,
)
TRAILING_EXACT = re.compile(
    rf"(?<!\w){amount('value')}\s+(?P<operator>exactly|precisely){SUFFIX}",
    re.I,
)


def price_comparisons(message):
    """Return independently grounded price bounds and text without comparisons.

    Bounds use integer paise. Approximate means ±10%; bounds never
    replace profile/cart limits or authorize spending. Ranges are inclusive.
    """
    value = (message or "").casefold()
    scrubbed = list(value)
    bounds = {}
    occupied = []

    def has_currency(match, names):
        return any(
            match.group(f"{name}_{side}")
            for name in names for side in ("prefix", "suffix")
        )

    def paise(match, name):
        result = int(Decimal(match.group(name).replace(",", "")) * 100)
        if not 0 < result <= MAX_PAISE:
            raise ValueError("Price must be positive and within the supported range")
        return result

    def apply(match, low, high):
        scope = "unit" if match.group("scope") else "total"
        for prefix, n, combine in (("min", low, max), ("max", high, min)):
            if n is not None:
                field = f"{prefix}_{scope}_paise"
                bounds[field] = combine(bounds.get(field, n), n)
        start, end = match.span()
        scrubbed[start:end] = " " * (end - start)
        occupied.append((start, end))

    for match in RANGE.finditer(value):
        if has_currency(match, ("low", "high")):
            if re.search(r"\b(?:not|no)\s+$", value[:match.start()]):
                raise ValueError("Ambiguous negated price range")
            lo, hi = paise(match, "low"), paise(match, "high")
            if lo > hi:
                raise ValueError("Price range minimum exceeds maximum")
            apply(match, lo, hi)

    for pattern in (SINGLE, TRAILING_EXACT):
        for match in pattern.finditer(value):
            if not has_currency(match, ("value",)) or any(
                match.start() < end and start < match.end() for start, end in occupied
            ):
                continue
            if re.search(r"\b(?:not|no|without spending|avoid spending)\s+$", value[:match.start()]):
                raise ValueError("Ambiguous negated price comparison")
            n = paise(match, "value")
            op = match.group("operator").casefold()
            if op in {"exactly", "precisely", "equal to"}:
                lo = hi = n
            elif op in {"around", "about", "approximately", "roughly"}:
                lo = int((Decimal(n) * Decimal("0.9")).to_integral_value(rounding=ROUND_CEILING))
                hi = min(
                    MAX_PAISE,
                    int((Decimal(n) * Decimal("1.1")).to_integral_value(rounding=ROUND_FLOOR)),
                )
            elif op in {"at least", "no less than", "not less than"}:
                lo, hi = n, None
            elif op in {"more than", "above", "over"}:
                lo, hi = min(MAX_PAISE + 1, n + 1), None
            elif op in {"under", "below", "less than"}:
                lo, hi = None, n - 1
            else:
                lo, hi = None, n
            apply(match, lo, hi)

    return bounds, "".join(scrubbed)


def format_price_bounds(bounds):
    parts = []
    for scope, label in (("total", "for the requested quantity"), ("unit", "per item")):
        low = bounds.get(f"min_{scope}_paise")
        high = bounds.get(f"max_{scope}_paise")
        if low is None and high is None:
            continue
        if low == high:
            phrase = f"exactly INR {low / 100:.2f}"
        elif low is not None and high is not None:
            phrase = f"INR {low / 100:.2f}–{high / 100:.2f}"
        elif low is not None:
            phrase = f"at least INR {low / 100:.2f}"
        else:
            phrase = f"at most INR {high / 100:.2f}"
        parts.append(f"{phrase} {label}")
    return " and ".join(parts)
