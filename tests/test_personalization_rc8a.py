from backend.catalogue.preferences import HistoryItem, PreferenceHistory, rank_items


def item(key, *, name="Paneer Bowl", restaurant="R1", cuisine="Indian", spice=3):
    return HistoryItem(key, name, restaurant, cuisine, spice)


def test_cold_start_preserves_the_supplied_baseline_order():
    candidates = [item("D2"), item("D1")]
    assert rank_items(PreferenceHistory(), candidates) == [
        ("D2", 0, ()),
        ("D1", 0, ()),
    ]


def test_exact_history_prioritizes_previously_ordered_eligible_dish():
    first, second = item("D1"), item("D2", name="Vegetable Wrap")
    history = PreferenceHistory.from_orders([[second]])
    ranked = rank_items(history, [first, second])
    assert [row[0] for row in ranked] == ["D2", "D1"]
    assert ranked[0][1] > ranked[1][1]
    assert "Previously ordered this dish" in ranked[0][2]


def test_history_never_introduces_missing_candidate():
    excluded = item("D1")
    eligible = item("D2", name="Vegetable Wrap")
    history = PreferenceHistory.from_orders([[excluded]])
    assert [row[0] for row in rank_items(history, [eligible])] == ["D2"]


def test_order_frequency_is_independent_of_duplicate_items_and_capped():
    one = item("D1")
    two = item("D2", name="Vegetable Wrap")
    history = PreferenceHistory.from_orders([[one, one, two]] * 60)
    assert history.order_count == 50
    assert history.dish_ids["D1"] == history.dish_ids["D2"]
    assert history.restaurants["R1"] == history.dish_ids["D1"]


def test_variants_case_and_recency_are_deterministic():
    regular = item("D1", name="Paneer Bowl (Regular)")
    large = item("D2", name="PANEER BOWL (Large)")
    recent = item("D3", name="Vegetable Wrap")
    history = PreferenceHistory.from_orders([[recent]] + [[]] * 20 + [[regular]])
    assert "Similar dish in your order history" in history.score(large)[1]
    assert history.dish_ids["D3"] > history.dish_ids["D1"]
    assert history.score(regular)[0] > history.score(large)[0]
