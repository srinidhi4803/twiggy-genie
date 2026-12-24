"use client";

import ReactMarkdown from "react-markdown";

import {
  formatMoney,
  searchResultSchema,
  toolCompletedSchema,
  toolFailedSchema,
  toolStartedSchema,
  type GenieEvent,
  type Turn,
} from "@/lib/genie-contracts";

const toolLabels: Record<string, string> = {
  search_restaurants: "Search restaurants",
  get_menu: "Read restaurant menu",
  view_cart: "Read your cart",
  add_to_cart: "Add an item to the cart",
  update_cart: "Update your cart",
  approve_cart_change: "Apply approved cart change",
  preview_order: "Prepare checkout preview",
  place_order: "Place confirmed order",
  track_order: "Track order",
  cancel_order: "Cancel order",
};

interface ToolActivity {
  id: string;
  name: string;
  status: "running" | "completed" | "failed" | "uncertain";
}

function activityFromEvents(events: GenieEvent[]) {
  const activity = new Map<string, ToolActivity>();

  for (const event of events) {
    if (event.event_type === "tool_started") {
      const result = toolStartedSchema.safeParse(event.payload);

      if (result.success) {
        const data = result.data;

        activity.set(data.call_id, {
          id: data.call_id,
          name: data.name,
          status: "running",
        });
      }
    }

    if (event.event_type === "tool_completed") {
      const result = toolCompletedSchema.safeParse(event.payload);

      if (result.success) {
        activity.set(result.data.call_id, {
          id: result.data.call_id,
          name: result.data.name,
          status: "completed",
        });
      }
    }

    if (event.event_type === "tool_failed") {
      const result = toolFailedSchema.safeParse(event.payload);

      if (result.success) {
        activity.set(result.data.call_id, {
          id: result.data.call_id,
          name: result.data.name,
          status: result.data.outcome_unknown ? "uncertain" : "failed",
        });
      }
    }
  }

  return Array.from(activity.values());
}

const actionLabels: Record<string, string> = {
  PREVIEW_CHECKOUT: "Review checkout",
  CONFIRM_CHECKOUT: "Confirm order",
  CONFIRM_HIGH_VALUE: "Confirm high-value order",
  DECLINE_CHECKOUT: "Decline checkout",
};

export function ChatTurn({
  turn,
  events,
  disabled,
  onLoadActivity,
  onSelectDish,
}: {
  turn: Turn;
  events: GenieEvent[];
  disabled: boolean;
  onLoadActivity: () => void;
  onSelectDish: (
    turnId: string,
    searchCallId: string,
    dishId: string,
  ) => void;
}) {
  const activity = activityFromEvents(events);

  const assistantEvent = [...events].reverse().find(
    (event) => event.event_type === "assistant_message",
  );

  const liveText =
    typeof assistantEvent?.payload.text === "string"
      ? assistantEvent.payload.text
      : null;

  const answer = turn.assistant_message ?? liveText;

  const search = [...events].reverse().find(
    (event) =>
      event.event_type === "tool_completed" &&
      event.payload.name === "search_restaurants",
  );

  const searchCallId =
    typeof search?.payload.call_id === "string"
      ? search.payload.call_id
      : null;

  const recommendations = searchResultSchema.safeParse(
    search?.payload.result,
  );

  const candidateDishes = recommendations.success
    ? recommendations.data.restaurants.flatMap(
        (match) => match.matching_dishes.map(
          (dish) => ({ dish, restaurant: match.restaurant }),
        ),
      )
    : [];

  const recommendationIds = assistantEvent?.payload.recommendation_ids;

  const dishes = Array.isArray(recommendationIds)
    ? recommendationIds.flatMap((id) =>
        candidateDishes.filter((candidate) => candidate.dish.id === id),
      )
    : candidateDishes.slice(0, 3);

  return (
    <article className="chat-turn">
      <div className="user-message">
        {turn.user_message ?? actionLabels[turn.action] ?? turn.action}
      </div>

      <div className="assistant-message">
        <div className="assistant-label">
          <span className="genie-avatar" aria-hidden="true">G</span>
          Genie
        </div>

        {activity.length > 0 && (
          <div className="tool-trace" aria-label="Tool activity">
            {activity.map((tool) => (
              <div key={tool.id} className="tool-row">
                <span
                  className={`tool-status ${tool.status}`}
                  aria-label={tool.status}
                >
                  {tool.status === "completed"
                    ? "✓"
                    : tool.status === "running"
                      ? "…"
                      : "!"}
                </span>
                <span>{toolLabels[tool.name] ?? tool.name}</span>
                <small>{tool.status}</small>
              </div>
            ))}
          </div>
        )}

        {events.length === 0 && turn.status !== "RUNNING" && (
          <button
            className="text-button"
            onClick={onLoadActivity}
            disabled={disabled}
          >
            View tool activity
          </button>
        )}

        {answer && (
          <div className="markdown-message">
            <ReactMarkdown
              components={{
                a: ({ children }) => <span>{children}</span>,
                img: () => null,
              }}
            >
              {answer}
            </ReactMarkdown>
          </div>
        )}

        {!answer && turn.status === "RUNNING" && (
          <p className="processing">Genie is working on your request...</p>
        )}

        {!answer && turn.status !== "RUNNING" && (
          <p className="processing">
            {turn.status === "INTERRUPTED"
              ? "Execution interrupted. Review your current cart and orders."
              : "No assistant response available."}
          </p>
        )}

        {dishes.length > 0 && (
          <div className="recommendation-grid">
            {dishes.map(({ dish, restaurant }) => (
              <div className="dish-card" key={dish.id}>
                <span className="dish-type">{dish.veg_type}</span>
                <h3>{dish.name}</h3>
                <p>{restaurant.name}</p>
                <div className="dish-meta">
                  <strong>{formatMoney(dish.price_paise)}</strong>
                  <span>{dish.eta_minutes} min</span>
                </div>
                <button
                  disabled={
                    disabled ||
                    turn.status !== "COMPLETED" ||
                    !searchCallId
                  }
                  onClick={() => {
                    if (searchCallId) {
                      onSelectDish(turn.id, searchCallId, dish.id);
                    }
                  }}
                >
                  Add to cart
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </article>
  );
}
