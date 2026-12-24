import { z } from "zod";

const uuid = z.string().uuid();
const money = z.number().int().nonnegative();

export const restaurantSchema = z.object({
  id: z.string(),
  name: z.string(),
  city: z.string(),
  cuisine: z.string(),
  rating: z.number(),
  open_hours: z.string(),
  is_open: z.boolean(),
  price_band: z.number(),
});

export const dishSchema = z.object({
  id: z.string(),
  restaurant_id: z.string(),
  name: z.string(),
  veg_type: z.string(),
  jain_friendly: z.boolean(),
  spice_level: z.number(),
  allergens: z.array(z.string()),
  price_paise: money,
  price_rupees: z.number(),
  quantity: z.number().int(),
  line_total_paise: money,
  prep_minutes: z.number(),
  eta_minutes: z.number(),
  rating: z.number(),
});

export const searchResultSchema = z.object({
  requested_restaurant_status: z.enum([
    "available",
    "not_found",
    "closed",
    "no_eligible_dishes",
  ]).nullable().optional(),
  restaurants: z.array(z.object({
    restaurant: restaurantSchema,
    distance_km: z.number().nonnegative().nullable().optional(),
    matching_dishes: z.array(dishSchema),
    matched_dish_count: z.number().int(),
  })),
  matching_restaurant_count: z.number().int(),
  matching_dish_count: z.number().int(),
  budget_paise: money,
});

export const cartLineSchema = z.object({
  dish_id: z.string(),
  name: z.string(),
  restaurant_id: z.string(),
  quantity: z.number().int().positive(),
  veg_type: z.string(),
  jain_friendly: z.boolean(),
  allergens: z.array(z.string()),
  unit_price_paise: money,
  line_total_paise: money,
});

export const cartSchema = z.object({
  cart_id: uuid.nullable(),
  version: z.number().int().nonnegative(),
  restaurant: restaurantSchema.nullable(),
  items: z.array(cartLineSchema),
  total_paise: money,
  total_rupees: z.number(),
  eta_minutes: z.number().nullable(),
  budget_paise: money,
  checkout_eligible: z.boolean(),
  requires_additional_approval: z.boolean(),
  issues: z.array(z.object({
    code: z.string(),
    message: z.string(),
    dish_id: z.string().nullable(),
  })),
});


export const cartBudgetQuoteSchema = z.object({
  approval_token: z.string(),
  original_budget_paise: money,
  proposed_total_paise: money,
  allow_up_to_2000: z.boolean(),
});

export const cartChangeResponseSchema = z.discriminatedUnion("status", [
  z.object({
    status: z.literal("updated"),
    cart: cartSchema,
  }),
  z.object({
    status: z.literal("budget_required"),
    quote: cartBudgetQuoteSchema,
  }),
]);

export type CartBudgetQuote = z.infer<typeof cartBudgetQuoteSchema>;
export type BudgetApprovalChoice = "exact" | "up_to_2000";

export const orderSchema = z.object({
  order_id: uuid,
  restaurant_id: z.string(),
  restaurant_name: z.string(),
  status: z.string(),
  total_paise: money,
  total_rupees: z.number(),
  eta_minutes: z.number(),
  city: z.string(),
  delivery_address: z.string(),
  created_at: z.string(),
  items: z.array(cartLineSchema.omit({
    restaurant_id: true,
  })),
  timeline: z.array(z.object({
    status: z.string(),
    occurred_at: z.string(),
  })),
  replayed: z.boolean(),
});

export const conversationSchema = z.object({
  id: uuid,
  title: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
});

export const actionSchema = z.enum([
  "MESSAGE",
  "PREVIEW_CHECKOUT",
  "CONFIRM_CHECKOUT",
  "CONFIRM_HIGH_VALUE",
  "DECLINE_CHECKOUT",
]);

export const turnSchema = z.object({
  id: uuid,
  conversation_id: uuid,
  client_request_id: uuid,
  turn_number: z.number().int(),
  action: actionSchema,
  user_message: z.string().nullable(),
  assistant_message: z.string().nullable(),
  target_checkout_id: uuid.nullable(),
  status: z.string(),
  model_provider: z.string().nullable(),
  model_name: z.string().nullable(),
  input_tokens: z.number().int().nullable(),
  output_tokens: z.number().int().nullable(),
  cost_microusd: z.number().int().nullable(),
  created_at: z.string(),
  finished_at: z.string().nullable(),
});

export const historySchema = z.object({
  conversation: conversationSchema,
  turns: z.array(turnSchema),
});

export const acceptedSchema = z.object({
  turn_id: uuid,
  status: z.string(),
  replayed: z.boolean(),
});

export const eventTypeSchema = z.enum([
  "turn_started",
  "tool_started",
  "tool_completed",
  "tool_failed",
  "clarification_requested",
  "checkout_preview",
  "confirmation_required",
  "order_placed",
  "assistant_message",
  "turn_completed",
  "turn_error",
  "turn_interrupted",
]);

export const eventSchema = z.object({
  sequence: z.number().int().positive().safe(),
  event_type: eventTypeSchema,
  payload: z.record(z.string(), z.unknown()),
  occurred_at: z.string(),
});

export const checkoutPreviewSchema = z.object({
  checkout_id: uuid,
  preview: z.object({
    expires_at: z.string(),
    cart: cartSchema,
    city: z.string(),
    delivery_address: z.string(),
    requires_additional_approval: z.boolean(),
  }),
});

export const highValueSchema = z.object({
  checkout_id: uuid,
  reason: z.string(),
  total_paise: money,
});

export const toolStartedSchema = z.object({
  call_id: z.string(),
  name: z.string(),
  mutating: z.boolean(),
  arguments: z.record(z.string(), z.unknown()),
});

export const toolCompletedSchema = z.object({
  call_id: z.string(),
  name: z.string(),
  result: z.unknown(),
});

export const toolFailedSchema = z.object({
  call_id: z.string(),
  name: z.string(),
  error_code: z.string(),
  outcome_unknown: z.boolean(),
});

export type Cart = z.infer<typeof cartSchema>;
export type Order = z.infer<typeof orderSchema>;
export type Dish = z.infer<typeof dishSchema>;
export type Conversation = z.infer<typeof conversationSchema>;
export type Turn = z.infer<typeof turnSchema>;
export type GenieEvent = z.infer<typeof eventSchema>;
export type CheckoutPreview = z.infer<typeof checkoutPreviewSchema>;
export type HighValueConfirmation = z.infer<typeof highValueSchema>;

export type TurnRequest =
  | {
      client_request_id: string;
      action: "MESSAGE";
      message: string;
    }
  | {
      client_request_id: string;
      action: "PREVIEW_CHECKOUT";
    }
  | {
      client_request_id: string;
      action:
        | "CONFIRM_CHECKOUT"
        | "CONFIRM_HIGH_VALUE"
        | "DECLINE_CHECKOUT";
      target_checkout_id: string;
    };

export function formatMoney(paise: number) {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  }).format(paise / 100);
}
