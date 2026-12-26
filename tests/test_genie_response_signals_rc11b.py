import pytest

from backend.genie.response_signals import (
    AFFIRMATIVE_REPLIES,
    NEGATIVE_REPLIES,
    normalize_reply,
)


@pytest.mark.parametrize(
    "message",
    ["Okay", " OK! ", "ALL RIGHT.", "Sure", "go ahead", "okay, go ahead", "yes please", "haan"],
)
def test_whole_affirmative_signal(message):
    assert normalize_reply(message) in AFFIRMATIVE_REPLIES


@pytest.mark.parametrize(
    "message",
    [
        "okay?",
        "okay, but change my cart",
        "not okay",
        "okay if it costs less",
        "yes and cancel",
        "approve up to 2000",
        "yes?",
        "okay, no",
        "yes, don't order",
        "is that okay",
        "no, not okay",
    ],
)
def test_ambiguous_or_other_actions_are_not_approval(message):
    assert normalize_reply(message) not in AFFIRMATIVE_REPLIES


@pytest.mark.parametrize("message", ["no", "No, thanks!", "not now", "cancel", "nahin"])
def test_whole_negative_signal(message):
    assert normalize_reply(message) in NEGATIVE_REPLIES
