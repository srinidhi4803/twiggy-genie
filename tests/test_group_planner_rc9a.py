from backend.group_orders.planner import Offer, choose_plan, split_bill


def offer(rid, did, total, eta=25, rating=4.0):
    return Offer(rid, did, total, eta, rating)


def test_equal_split_preserves_every_paise():
    assert split_bill([100, 101, 103], "equal") == (102, 101, 101)
    assert split_bill([100, 101, 103], "by_item") == (100, 101, 103)
    assert sum(split_bill([1, 2, 2], "equal")) == 5


def test_planner_requires_a_single_restaurant():
    choices = {
        "a": [offer("R1", "D1", 100), offer("R2", "D2", 130)],
        "b": [offer("R2", "D3", 150), offer("R3", "D4", 100)],
    }
    result = choose_plan(choices, {"a": None, "b": None}, budget_paise=300, split_mode="by_item")
    assert result.restaurant_id == "R2"
    assert result.total_paise == 280
    assert [entry.dish_id for entry in result.offers] == ["D2", "D3"]
    assert (
        choose_plan(choices, {"a": None, "b": None}, budget_paise=279, split_mode="by_item") is None
    )


def test_individual_budget_and_equal_share_are_distinct():
    choices = {"a": [offer("R1", "D1", 100)], "b": [offer("R1", "D2", 200)]}
    caps = {"a": 100, "b": 200}
    assert choose_plan(choices, caps, budget_paise=300, split_mode="by_item") is not None
    assert choose_plan(choices, caps, budget_paise=300, split_mode="equal") is None
    assert choose_plan(choices, {"a": 99, "b": 200}, budget_paise=300, split_mode="by_item") is None


def test_planner_chooses_cheapest_then_deterministic_eta_rating_and_id():
    choices = {
        "a": [
            offer("R1", "D1", 100, 30, 5),
            offer("R1", "D2", 100, 20, 4),
            offer("R1", "D3", 100, 20, 4.5),
            offer("R1", "D4", 120, 10, 5),
        ],
        "b": [offer("R1", "D5", 100)],
    }
    caps = {"a": None, "b": None}
    result = choose_plan(choices, caps, budget_paise=250, split_mode="equal")
    assert result.offers[0].dish_id == "D3"
    assert result.total_paise == 200
    assert result.eta_minutes == 25
    assert (
        choose_plan(
            {key: list(reversed(values)) for key, values in choices.items()},
            caps,
            budget_paise=250,
            split_mode="equal",
        )
        == result
    )


def test_group_never_returns_partial_assignment():
    assert (
        choose_plan(
            {"a": [offer("R1", "D1", 100)], "b": []},
            {"a": None, "b": None},
            budget_paise=500,
            split_mode="by_item",
        )
        is None
    )
