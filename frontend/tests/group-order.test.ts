import assert from "node:assert/strict";
import test from "node:test";

import {
  groupApplySchema,
  groupPlanSchema,
  groupRequestSchema,
  groupSplitIsCurrent,
} from "../src/lib/group-order";

const restaurant = {
  id: "R001", name: "Example Kitchen", city: "Delhi", cuisine: "Indian",
  rating: 4.5, open_hours: "10:00-23:00", is_open: true, price_band: 1,
};
const dish = {
  id: "D0001", restaurant_id: restaurant.id, name: "Masala Dosa",
  veg_type: "veg", jain_friendly: false, spice_level: 3, allergens: ["gluten"],
  price_paise: 12501, price_rupees: 125.01, quantity: 1, line_total_paise: 12501,
  prep_minutes: 12, eta_minutes: 25, rating: 4.5,
};

function allocations(mode: "by_item" | "equal") {
  return [
    { participant_id: "P1", dish, share_paise: mode === "equal" ? 18752 : 12501 },
    {
      participant_id: "P2",
      dish: { ...dish, quantity: 2, line_total_paise: 25002 },
      share_paise: mode === "equal" ? 18751 : 25002,
    },
  ];
}

function plan(mode: "by_item" | "equal" = "by_item") {
  return {
    status: "READY", message: "Review", participant_count: 2, split_mode: mode,
    effective_budget_paise: 50000, requested_budget_paise: 50000,
    minimum_required_paise: null, cart_version: 0,
    requires_additional_approval: false, restaurant,
    allocations: allocations(mode), total_paise: 37503, eta_minutes: 25,
    constraints_to_carry: { diet: "veg", allergens: ["peanut"], budget: 500, max_eta_minutes: 30 },
    group_plan_token: "opaque-test-token", expires_in_seconds: 300,
  };
}

function staged() {
  return {
    cart: {
      cart_id: "a6753807-482f-443c-93bf-778760ca7f70",
      version: 1, restaurant, total_paise: 37503, total_rupees: 375.03,
      eta_minutes: 25, budget_paise: 50000, checkout_eligible: true,
      requires_additional_approval: false, issues: [],
      items: [{
        dish_id: dish.id, name: dish.name, restaurant_id: restaurant.id,
        quantity: 3, veg_type: dish.veg_type, jain_friendly: false,
        allergens: dish.allergens, unit_price_paise: 12501, line_total_paise: 37503,
      }],
    },
    allocations: allocations("equal"), split_mode: "equal", message: "Staged",
  };
}

test("accepts exact by-item and integer-paise equal splits, including odd remainder", () => {
  assert.equal(groupPlanSchema.safeParse(plan()).success, true);
  assert.equal(groupPlanSchema.safeParse(plan("equal")).success, true);
});

test("rejects invalid split even when shares still sum to total", () => {
  const invalid = plan("equal");
  invalid.allocations[0].share_paise -= 1;
  invalid.allocations[1].share_paise += 1;
  assert.equal(groupPlanSchema.safeParse(invalid).success, false);
});

test("requires an opaque plan token, exact line totals and one restaurant", () => {
  assert.equal(groupPlanSchema.safeParse({ ...plan(), group_plan_token: "" }).success, false);
  const invalid = plan();
  invalid.allocations[0].dish = { ...dish, restaurant_id: "R002" };
  assert.equal(groupPlanSchema.safeParse(invalid).success, false);
  invalid.allocations[0].dish = { ...dish, line_total_paise: 12502 };
  assert.equal(groupPlanSchema.safeParse(invalid).success, false);
});

test("unavailable plan cannot contain a usable token or allocations", () => {
  const unavailable = {
    ...plan(), status: "BUDGET_APPROVAL_REQUIRED", restaurant: null, allocations: [],
    total_paise: null, eta_minutes: null, constraints_to_carry: null,
    group_plan_token: null, expires_in_seconds: null, minimum_required_paise: 75000,
  };
  assert.equal(groupPlanSchema.safeParse(unavailable).success, true);
  assert.equal(groupPlanSchema.safeParse({ ...unavailable, group_plan_token: "bad" }).success, false);
});

test("rejects duplicate participant IDs, excessive quantity and inconsistent spice bounds", () => {
  const p = { participant_id: "P1", allergens: [], quantity: 1 };
  const q = { ...p, participant_id: "P2" };
  assert.equal(groupRequestSchema.safeParse({ participants: [p, q], split_mode: "equal" }).success, true);
  for (const pair of [[p, { ...p, participant_id: "p1" }], [p, { ...q, quantity: 100 }],
    [p, { ...q, spice_min: 5, spice_max: 2 }]]) {
    assert.equal(groupRequestSchema.safeParse({ participants: pair, split_mode: "equal" }).success, false);
  }
});

test("aggregates repeated dish quantities and rejects altered staged cart", () => {
  assert.equal(groupApplySchema.safeParse(staged()).success, true);
  const invalid = staged();
  invalid.cart.items[0].quantity = 2;
  assert.equal(groupApplySchema.safeParse(invalid).success, false);
});

test("bill split is visible only for the exact staged cart version", () => {
  const current = groupApplySchema.parse(staged());
  assert.equal(groupSplitIsCurrent(current, current.cart), true);
  assert.equal(groupSplitIsCurrent(current, null), false);
  assert.equal(groupSplitIsCurrent(current, { ...current.cart, version: 2 }), false);
  assert.equal(groupSplitIsCurrent(current, { ...current.cart, total_paise: 1 }), false);
  assert.equal(groupSplitIsCurrent(current, { ...current.cart, cart_id: null }), false);
});

test("staged shared chat supports multiple distinct dishes per participant", () => {
  const base = staged();
  const second = { ...dish, id: "D0002", name: "Rice", price_paise: 2000,
    price_rupees: 20, line_total_paise: 2000 };
  const result = {
    ...base, split_mode: "by_item",
    allocations: [
      ...allocations("by_item"),
      { participant_id: "P1", dish: second, share_paise: 2000 },
    ],
    cart: {
      ...base.cart, total_paise: 39503, total_rupees: 395.03,
      items: [...base.cart.items, { ...base.cart.items[0], dish_id: second.id,
        name: second.name, quantity: 1, unit_price_paise: 2000, line_total_paise: 2000 }],
    },
  };
  assert.equal(groupApplySchema.safeParse(result).success, true);
  const duplicate = { ...result, allocations: [...result.allocations, result.allocations[2]] };
  assert.equal(groupApplySchema.safeParse(duplicate).success, false);
});
