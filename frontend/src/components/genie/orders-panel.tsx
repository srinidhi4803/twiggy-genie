"use client";

import { useEffect, useState } from "react";

import { readableError } from "@/lib/api";
import { genieApi } from "@/lib/genie-api";

import {
  formatMoney,
  type Order,
} from "@/lib/genie-contracts";

import type { Workspace } from "@/lib/workspace-contract";

function statusLabel(status: string) {
  return status.toLowerCase().replaceAll("_", " ");
}

export function OrdersPanel({
  orders,
  onRefresh,
}: {
  orders: Workspace["orders"];
  onRefresh: () => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<Order | null>(null);
  const [error, setError] = useState("");
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    if (!selected) return;

    const controller = new AbortController();

    function load() {
      genieApi.order(selected!, controller.signal)
        .then(setDetail)
        .catch((reason) => {
          if (!controller.signal.aborted) {
            setError(readableError(reason));
          }
        });
    }

    load();

    const timer = window.setInterval(load, 5000);

    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [selected]);

  async function cancel() {
    if (!detail || cancelling) return;

    if (!window.confirm("Cancel this simulated order?")) return;

    setCancelling(true);
    setError("");

    try {
      setDetail(await genieApi.cancelOrder(detail.order_id));
      onRefresh();
    } catch (reason) {
      setError(readableError(reason));
    } finally {
      setCancelling(false);
    }
  }

  return (
    <section className="side-card">
      <div className="section-heading">
        <h2>Recent orders</h2>
      </div>

      {orders.length === 0 && (
        <p className="muted">No orders yet.</p>
      )}

      {orders.map((order) => (
        <button
          className="order-summary"
          key={order.order_id}
          onClick={() => {
            setDetail(null);
            setError("");
            setSelected(
              selected === order.order_id ? null : order.order_id,
            );
          }}
        >
          <span>
            <strong>{order.restaurant_name}</strong>
            <small className="order-status">{statusLabel(order.status)}</small>
          </span>
          <strong>{formatMoney(order.total_paise)}</strong>
        </button>
      ))}

      {selected && (
        <div className="order-details">
          <h3>Order tracking</h3>

          {error && <p className="form-error" role="alert">{error}</p>}

          {!detail && !error && <p className="muted">Loading...</p>}

          {detail && detail.order_id === selected && (
            <>
              <p className="order-status">{statusLabel(detail.status)}</p>

              {detail.items.map((item) => (
                <p key={item.dish_id}>
                  {item.quantity} × {item.name}
                </p>
              ))}

              <ol className="order-timeline">
                {detail.timeline.map((event, index) => (
                  <li key={`${event.status}-${index}`}>
                    <strong>{statusLabel(event.status)}</strong>
                    <small>
                      {new Date(event.occurred_at).toLocaleTimeString(
                        "en-IN",
                        {
                          hour: "2-digit",
                          minute: "2-digit",
                        },
                      )}
                    </small>
                  </li>
                ))}
              </ol>

              {["PLACED", "ACCEPTED"].includes(detail.status) && (
                <button
                  className="secondary-button"
                  disabled={cancelling}
                  onClick={cancel}
                >
                  Cancel order
                </button>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
