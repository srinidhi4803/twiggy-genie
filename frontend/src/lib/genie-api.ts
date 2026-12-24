import { z } from "zod";

import { apiRequest } from "./api";

import {
  acceptedSchema,
  cartSchema,
  cartChangeResponseSchema,
  type BudgetApprovalChoice,
  conversationSchema,
  historySchema,
  orderSchema,
  turnSchema,
  type TurnRequest,
} from "./genie-contracts";

const base = "/api/commerce";
const conversations = `${base}/genie/conversations`;

function conversationPath(id: string) {
  return `${conversations}/${encodeURIComponent(id)}`;
}

export function turnPath(conversationId: string, turnId: string) {
  return `${conversationPath(conversationId)}/turns/${encodeURIComponent(turnId)}`;
}

export const genieApi = {
  conversations(signal?: AbortSignal) {
    return apiRequest(
      conversations,
      z.array(conversationSchema),
      { signal },
    );
  },

  createConversation() {
    return apiRequest(
      conversations,
      conversationSchema,
      { method: "POST" },
    );
  },

  history(conversationId: string, signal?: AbortSignal) {
    return apiRequest(
      conversationPath(conversationId),
      historySchema,
      { signal },
    );
  },

  submitTurn(conversationId: string, body: TurnRequest) {
    return apiRequest(
      `${conversationPath(conversationId)}/turns`,
      acceptedSchema,
      {
        method: "POST",
        body,
      },
    );
  },

  turn(
    conversationId: string,
    turnId: string,
    signal?: AbortSignal,
  ) {
    return apiRequest(
      turnPath(conversationId, turnId),
      turnSchema,
      { signal },
    );
  },

  cart(signal?: AbortSignal) {
    return apiRequest(
      `${base}/cart`,
      cartSchema,
      { signal },
    );
  },

  requestCartChange(
    operation: "add" | "set_quantity",
    dishId: string,
    quantity: number,
    expectedVersion: number,
  ) {
    return apiRequest(
      `${base}/cart/change`,
      cartChangeResponseSchema,
      {
        method: "POST",
        body: {
          operation,
          dish_id: dishId,
          quantity,
          expected_version: expectedVersion,
        },
      },
    );
  },

  addRecommendation(
    turnId: string,
    searchCallId: string,
    dishId: string,
    expectedVersion: number,
  ) {
    return apiRequest(
      `${base}/cart/change/recommendation`,
      cartChangeResponseSchema,
      {
        method: "POST",
        body: {
          turn_id: turnId,
          search_call_id: searchCallId,
          dish_id: dishId,
          expected_version: expectedVersion,
        },
      },
    );
  },

  approveCartChange(
    approvalToken: string,
    choice: BudgetApprovalChoice,
  ) {
    return apiRequest(
      `${base}/cart/change/approve`,
      cartSchema,
      {
        method: "POST",
        body: {
          approval_token: approvalToken,
          choice,
        },
      },
    );
  },

  updateQuantity(
    dishId: string,
    quantity: number,
    expectedVersion: number,
  ) {
    return apiRequest(
      `${base}/cart`,
      cartSchema,
      {
        method: "PATCH",
        body: {
          operation: quantity === 0 ? "remove" : "set_quantity",
          dish_id: dishId,
          ...(quantity > 0 ? { quantity } : {}),
          expected_version: expectedVersion,
        },
      },
    );
  },

  clearCart(expectedVersion: number) {
    return apiRequest(
      `${base}/cart`,
      cartSchema,
      {
        method: "PATCH",
        body: {
          operation: "clear",
          expected_version: expectedVersion,
        },
      },
    );
  },

  order(orderId: string, signal?: AbortSignal) {
    return apiRequest(
      `${base}/orders/${encodeURIComponent(orderId)}`,
      orderSchema,
      { signal },
    );
  },

  cancelOrder(orderId: string) {
    return apiRequest(
      `${base}/orders/${encodeURIComponent(orderId)}/cancel`,
      orderSchema,
      { method: "POST" },
    );
  },
};
