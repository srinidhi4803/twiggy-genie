import { z } from "zod";

import { apiRequest, dietSchema } from "./api";
import { cartSchema, dishSchema, restaurantSchema } from "./genie-contracts";

const money = z.number().int().nonnegative();
const budget = z.number().int().positive().max(21_474_836);
const spice = z.number().int().min(0).max(5);
const participantId = z.string().regex(/^[A-Za-z0-9_-]{1,32}$/);
export const splitModeSchema = z.enum(["by_item", "equal"]);
export const mealTypeSchema = z.enum(["breakfast", "lunch", "dinner", "snack", "dessert"]);

export const groupParticipantSchema = z.object({
  participant_id: participantId,
  dish_query: z.string().trim().min(1).max(120).optional(),
  meal_type: mealTypeSchema.optional(),
  diet: dietSchema.optional(),
  allergens: z.array(z.string()).max(32),
  quantity: z.number().int().min(1).max(100),
  budget: budget.optional(),
  spice_min: spice.optional(),
  spice_max: spice.optional(),
}).refine(
  (person) => person.spice_min === undefined || person.spice_max === undefined ||
    person.spice_min <= person.spice_max,
  { message: "Minimum spice cannot exceed maximum spice." },
);

export const groupRequestSchema = z.object({
  participants: z.array(groupParticipantSchema).min(2).max(20),
  budget: budget.optional(),
  max_eta_minutes: z.number().int().min(1).max(240).optional(),
  split_mode: splitModeSchema,
}).superRefine((request, context) => {
  const identifiers = request.participants.map((person) => person.participant_id.toLowerCase());
  if (new Set(identifiers).size !== identifiers.length) {
    context.addIssue({ code: "custom", message: "Participant IDs must be unique." });
  }
  if (request.participants.reduce((sum, person) => sum + person.quantity, 0) > 100) {
    context.addIssue({ code: "custom", message: "A group can order at most 100 servings." });
  }
});

const allocationSchema = z.object({
  participant_id: participantId,
  dish: dishSchema,
  share_paise: money,
});

const constraintsSchema = z.object({
  diet: dietSchema.nullable(),
  allergens: z.array(z.string()),
  budget: budget.nullable(),
  max_eta_minutes: z.number().nullable(),
});

const commonPlan = z.object({
  message: z.string(),
  participant_count: z.number().int().min(2).max(20),
  split_mode: splitModeSchema,
  effective_budget_paise: money,
  requested_budget_paise: money.nullable(),
  minimum_required_paise: money.nullable(),
  cart_version: z.number().int().nonnegative(),
  requires_additional_approval: z.boolean(),
});

export const readyGroupPlanSchema = commonPlan.extend({
  status: z.literal("READY"),
  restaurant: restaurantSchema,
  allocations: z.array(allocationSchema).min(2).max(20),
  total_paise: money,
  eta_minutes: z.number().int().positive(),
  constraints_to_carry: constraintsSchema,
  group_plan_token: z.string().min(1).max(32768),
  expires_in_seconds: z.number().int().min(1).max(300),
});

const unavailablePlan = commonPlan.extend({
  restaurant: z.null(),
  allocations: z.array(allocationSchema).length(0),
  total_paise: z.null(),
  eta_minutes: z.null(),
  constraints_to_carry: z.null(),
  group_plan_token: z.null(),
  expires_in_seconds: z.null(),
});

type Allocation = z.infer<typeof allocationSchema>;

function validBill(allocations: Allocation[], total: number, mode: z.infer<typeof splitModeSchema>) {
  const equalShare = Math.floor(total / allocations.length);
  const remainder = total % allocations.length;
  return new Set(allocations.map((row) => row.participant_id.toLowerCase())).size === allocations.length
    && allocations.every((row, index) => row.dish.quantity > 0
      && row.dish.line_total_paise === row.dish.price_paise * row.dish.quantity
      && row.share_paise === (mode === "by_item"
        ? row.dish.line_total_paise
        : equalShare + Number(index < remainder)))
    && allocations.reduce((sum, row) => sum + row.dish.line_total_paise, 0) === total
    && allocations.reduce((sum, row) => sum + row.share_paise, 0) === total;
}

export const groupPlanSchema = z.discriminatedUnion("status", [
  readyGroupPlanSchema,
  unavailablePlan.extend({ status: z.literal("NO_FEASIBLE_PLAN") }),
  unavailablePlan.extend({ status: z.literal("BUDGET_APPROVAL_REQUIRED") }),
  unavailablePlan.extend({ status: z.literal("CART_NOT_EMPTY") }),
]).superRefine((plan, context) => {
  if (plan.status !== "READY") return;
  if (
    plan.allocations.length !== plan.participant_count ||
    !validBill(plan.allocations, plan.total_paise, plan.split_mode) ||
    plan.allocations.some((row) => row.dish.restaurant_id !== plan.restaurant.id) ||
    plan.total_paise > plan.effective_budget_paise
  ) {
    context.addIssue({ code: "custom", message: "Group plan bill is inconsistent." });
  }
});

// Chat participants may select multiple dishes. Legacy plans still require exactly one
// allocation per participant and retain their original validation.
function validStagedBill(rows: Allocation[], total: number, mode: SplitMode) {
  const shares = new Map<string, number>();
  const keys = new Set<string>();
  for (const row of rows) {
    const key = row.participant_id.toLowerCase();
    const line = key + ":" + row.dish.id;
    if (keys.has(line) || row.dish.quantity <= 0 || row.dish.line_total_paise !== row.dish.price_paise * row.dish.quantity ||
        (mode === "by_item" && row.share_paise !== row.dish.line_total_paise)) return false;
    keys.add(line);
    shares.set(key, (shares.get(key) ?? 0) + row.share_paise);
  }
  if (shares.size < 2 || shares.size > 20 ||
      rows.reduce((sum, row) => sum + row.dish.line_total_paise, 0) !== total ||
      [...shares.values()].reduce((sum, share) => sum + share, 0) !== total) return false;
  return mode === "by_item" || [...shares.values()].every((share, index) =>
    share === Math.floor(total / shares.size) + Number(index < total % shares.size));
}

export const groupApplySchema = z.object({
  cart: cartSchema,
  allocations: z.array(allocationSchema).min(2).max(100),
  split_mode: splitModeSchema,
  message: z.string(),
}).superRefine((result, context) => {
  const quantities = new Map<string, number>();
  const prices = new Map<string, number>();
  for (const row of result.allocations) {
    quantities.set(row.dish.id, (quantities.get(row.dish.id) ?? 0) + row.dish.quantity);
    if (prices.has(row.dish.id) && prices.get(row.dish.id) !== row.dish.price_paise) {
      context.addIssue({ code: "custom", message: "Repeated dish prices do not match." });
    }
    prices.set(row.dish.id, row.dish.price_paise);
  }
  if (
    !validStagedBill(result.allocations, result.cart.total_paise, result.split_mode) ||
    !result.cart.checkout_eligible ||
    result.cart.items.length !== quantities.size ||
    result.cart.restaurant === null ||
    result.allocations.some((row) => row.dish.restaurant_id !== result.cart.restaurant?.id) ||
    result.cart.items.some((item) => quantities.get(item.dish_id) !== item.quantity ||
      prices.get(item.dish_id) !== item.unit_price_paise ||
      item.restaurant_id !== result.cart.restaurant?.id ||
      item.line_total_paise !== item.unit_price_paise * item.quantity)
  ) {
    context.addIssue({ code: "custom", message: "Staged group cart does not match its allocation." });
  }
});

export type GroupRequest = z.infer<typeof groupRequestSchema>;
export type GroupPlan = z.infer<typeof groupPlanSchema>;
export type ReadyGroupPlan = z.infer<typeof readyGroupPlanSchema>;
export type GroupApplyResult = z.infer<typeof groupApplySchema>;
export type GroupAllocation = Allocation;
export type SplitMode = z.infer<typeof splitModeSchema>;

export function groupSplitIsCurrent(split: GroupApplyResult, cart: z.infer<typeof cartSchema> | null) {
  return cart !== null && cart.cart_id === split.cart.cart_id &&
    cart.version === split.cart.version && cart.total_paise === split.cart.total_paise;
}

export function participantLabel(id: string) {
  return /^P\d+$/.test(id) ? `Person ${id.slice(1)}` : id;
}

export const groupApi = {
  plan(request: GroupRequest) {
    return apiRequest("/api/commerce/cart/group/plan", groupPlanSchema, {
      method: "POST",
      body: groupRequestSchema.parse(request),
    });
  },
  apply(token: string) {
    return apiRequest("/api/commerce/cart/group/apply", groupApplySchema, {
      method: "POST",
      body: { group_plan_token: token },
    });
  },
};
