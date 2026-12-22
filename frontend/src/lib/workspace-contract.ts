import { z } from "zod";

import {
  checkoutPreviewSchema,
  turnSchema,
} from "./genie-contracts";

export const workspaceSchema = z.object({
  checkout: z.object({
    checkout_id: z.string().uuid(),
    conversation_id: z.string().uuid(),
    status: z.string(),
    preview: checkoutPreviewSchema.shape.preview,
  }).nullable(),

  running_turn: turnSchema.nullable(),

  orders: z.array(z.object({
    order_id: z.string().uuid(),
    restaurant_name: z.string(),
    status: z.string(),
    total_paise: z.number().int().nonnegative(),
    eta_minutes: z.number(),
    created_at: z.string(),
  })),
});

export type Workspace = z.infer<typeof workspaceSchema>;
export type PendingCheckout = NonNullable<Workspace["checkout"]>;
