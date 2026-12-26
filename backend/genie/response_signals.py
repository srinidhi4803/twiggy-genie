"""Conservative whole-message dialogue signals; never grant authority themselves."""

import unicodedata

# These replies are meaningful only in a specific, current pending interaction.
AFFIRMATIVE_REPLIES = frozenset(
    {
        "yes",
        "yes please",
        "yes, please",
        "okay",
        "ok",
        "okay please",
        "okay, please",
        "ok please",
        "sure",
        "sure please",
        "sure, please",
        "alright",
        "all right",
        "fine",
        "sounds good",
        "go ahead",
        "please go ahead",
        "yes go ahead",
        "yes, go ahead",
        "okay go ahead",
        "okay, go ahead",
        "ok go ahead",
        "ok, go ahead",
        "proceed",
        "please proceed",
        "haan",
        "haan please",
        "haan karo",
    }
)

NEGATIVE_REPLIES = frozenset(
    {
        "no",
        "no thanks",
        "no, thanks",
        "nope",
        "not now",
        "decline",
        "cancel",
        "nahi",
        "nahin",
    }
)


def normalize_reply(message: str | None) -> str:
    """Normalize case, spacing and terminal emphasis, not question or compound clauses."""
    value = unicodedata.normalize("NFKC", message or "").casefold()
    value = value.replace("\u2019", "'")
    return " ".join(value.split()).rstrip(".!").strip()
