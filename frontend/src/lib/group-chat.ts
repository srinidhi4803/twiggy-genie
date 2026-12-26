import { z } from "zod";
import { apiRequest } from "./api";
import { dishSchema } from "./genie-contracts";
import { groupApplySchema } from "./group-order";

const uuid = z.string().uuid();
const money = z.number().int().nonnegative();
const option = z.object({ dish: dishSchema, restaurant_name: z.string() });
const message = z.object({
  id: uuid, sender_id: uuid.nullable(), kind: z.enum(["member", "genie"]),
  text: z.string(), at: z.string(), options: z.array(option),
  request_id: uuid.nullable(),
});
const person = z.object({
  user_id: uuid, items: z.array(option), confirmed: z.boolean(),
  total_paise: money, share_paise: money, budget_paise: money.nullable(),
});
const chatSchema = z.object({
  version: z.number().int().positive(), started_at: z.string(),
  messages: z.array(message), people: z.array(person),
  group_budget_paise: money, total_paise: money, restaurant_id: z.string().nullable(),
  all_confirmed: z.boolean(), profiles_current: z.boolean(), placed_at: z.string().nullable().default(null), status: z.enum(["OPEN", "STAGED", "CLOSED"]),
});
export type ChatView = z.infer<typeof chatSchema>;
export type ChatOption = z.infer<typeof option>;
export type ChoiceLine = { dish_id: string; quantity: number; expected_unit_price_paise: number };
const path = (id: string) => "/api/commerce/groups/" + uuid.parse(id) + "/chat";
export const chatApi = {
  get(id: string, signal?: AbortSignal) {
    return apiRequest(path(id), chatSchema, { signal });
  },
  send(id: string, started_at: string, request_id: string, text: string, ask_genie: boolean, quantity: number) {
    return apiRequest(path(id) + "/messages", chatSchema, { method: "POST", body: { started_at, request_id, text, ask_genie, quantity } });
  },
  choose(id: string, expected_version: number, items: ChoiceLine[]) {
    return apiRequest(path(id) + "/choices", chatSchema, { method: "PUT", body: { expected_version, items } });
  },
  ready(id: string, expected_version: number, ready: boolean) {
    return apiRequest(path(id) + "/ready", chatSchema, { method: "PUT", body: { expected_version, ready } });
  },
  stage(id: string, expected_version: number, expected_cart_version: number, expected_total_paise: number, authorize_group_budget: boolean) {
    return apiRequest(path(id) + "/stage", groupApplySchema, { method: "POST",
      body: { expected_version, expected_cart_version, expected_total_paise, authorize_group_budget } });
  },
};
