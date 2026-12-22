"use client";

import {
  formatMoney,
  type Cart,
  type TurnRequest,
} from "@/lib/genie-contracts";

import type { PendingCheckout } from "@/lib/workspace-contract";

interface Props {
  cart: Cart | null;
  checkout: PendingCheckout | null;
  activeId: string | null;
  disabled: boolean;
  onQuantity: (id: string, quantity: number) => void;
  onClear: () => void;
  onPreview: () => void;
  onConfirm: (
    action: Exclude<TurnRequest["action"], "MESSAGE" | "PREVIEW_CHECKOUT">,
    checkoutId: string,
  ) => void;
  onOpenConversation: (id: string) => void;
}

export function CartPanel({
  cart,
  checkout,
  activeId,
  disabled,
  onQuantity,
  onClear,
  onPreview,
  onConfirm,
  onOpenConversation,
}: Props) {
  const awaiting =
    checkout?.status === "AWAITING_CONFIRMATION" ||
    checkout?.status === "AWAITING_HIGH_VALUE_CONFIRMATION";

  return (
    <section className="side-card">
      <div className="section-heading">
        <h2>Your cart</h2>
        {cart?.items.length ? (
          <button
            className="text-button"
            disabled={disabled}
            onClick={onClear}
          >
            Clear
          </button>
        ) : null}
      </div>

      {!cart && <p className="muted">Loading cart...</p>}

      {cart?.items.length === 0 && (
        <div className="empty-cart">
          <p>Your cart is empty.</p>
          <small>Ask Genie to find something you&apos;ll enjoy.</small>
        </div>
      )}

      {cart?.restaurant && (
        <p className="restaurant-name">{cart.restaurant.name}</p>
      )}

      {cart?.items.map((item) => (
        <div className="cart-item" key={item.dish_id}>
          <div>
            <strong>{item.name}</strong>
            <small>{formatMoney(item.unit_price_paise)} each</small>
            <div className="quantity-control">
              <button
                aria-label={`Decrease ${item.name} quantity`}
                disabled={disabled}
                onClick={() => onQuantity(item.dish_id, item.quantity - 1)}
              >
                −
              </button>
              <span>{item.quantity}</span>
              <button
                aria-label={`Increase ${item.name} quantity`}
                disabled={disabled || item.quantity >= 100}
                onClick={() => onQuantity(item.dish_id, item.quantity + 1)}
              >
                +
              </button>
            </div>
          </div>
          <strong>{formatMoney(item.line_total_paise)}</strong>
        </div>
      ))}

      {cart && (
        <>
          <div className="cart-totals">
            <div>
              <span>Budget</span>
              <span>{formatMoney(cart.budget_paise)}</span>
            </div>
            {cart.eta_minutes !== null && (
              <div>
                <span>Estimated delivery</span>
                <span>{cart.eta_minutes} min</span>
              </div>
            )}
            <div className="cart-total">
              <strong>Total</strong>
              <strong>{formatMoney(cart.total_paise)}</strong>
            </div>
          </div>

          {cart.issues.map((issue, index) => (
            <p key={`${issue.code}-${index}`} className="form-error">
              {issue.message}
            </p>
          ))}

          {!checkout && (
            <button
              className="primary-button"
              disabled={
                disabled ||
                !cart.items.length ||
                !cart.checkout_eligible
              }
              onClick={onPreview}
            >
              Review checkout
            </button>
          )}
        </>
      )}

      {checkout && (
        <div className="checkout-box">
          <h3>
            {checkout.status === "AWAITING_HIGH_VALUE_CONFIRMATION"
              ? "Additional approval required"
              : "Review your order"}
          </h3>

          <p>
            {formatMoney(checkout.preview.cart.total_paise)}
            {" · "}
            {checkout.preview.cart.eta_minutes} min
          </p>

          <small>{checkout.preview.delivery_address}</small>

          {awaiting && activeId === checkout.conversation_id ? (
            <>
              <p className="muted">
                No order will be placed until you confirm.
              </p>

              <button
                className="primary-button"
                disabled={disabled}
                onClick={() => onConfirm(
                  checkout.status === "AWAITING_HIGH_VALUE_CONFIRMATION"
                    ? "CONFIRM_HIGH_VALUE"
                    : "CONFIRM_CHECKOUT",
                  checkout.checkout_id,
                )}
              >
                {checkout.status === "AWAITING_HIGH_VALUE_CONFIRMATION"
                  ? "Confirm high-value order"
                  : "Confirm order"}
              </button>

              <button
                className="secondary-button"
                disabled={disabled}
                onClick={() => onConfirm(
                  "DECLINE_CHECKOUT",
                  checkout.checkout_id,
                )}
              >
                Not now
              </button>
            </>
          ) : awaiting ? (
            <button
              className="primary-button"
              disabled={disabled}
              onClick={() => onOpenConversation(checkout.conversation_id)}
            >
              Open checkout conversation
            </button>
          ) : (
            <p className="form-error">
              Checkout is being verified. Do not submit it again.
            </p>
          )}
        </div>
      )}
    </section>
  );
}
