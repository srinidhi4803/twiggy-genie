"use client";

import {
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
} from "react";

import {
  accountApi,
  ApiError,
  readableError,
  type User,
} from "@/lib/api";

import {
  formatMoney,
  type TurnRequest,
} from "@/lib/genie-contracts";

import { useGenie } from "@/lib/use-genie";
import { groupSplitIsCurrent, type GroupApplyResult } from "@/lib/group-order";
import { clearInviteFragment, readInviteFragment, subscribeInviteFragment } from "@/lib/collaborative-groups";

import { ChatTurn } from "./chat-turn";
import { CartPanel } from "./cart-panel";
import { OrdersPanel } from "./orders-panel";
import { GroupBillSummary, GroupOrderPanel } from "./group-order-panel";
import { CollaborativeGroupPanel } from "./collaborative-group-panel";

const suggestions = [
  "Find something tasty within my budget",
  "Find a vegetarian meal arriving within 30 minutes",
  "Recommend a spicy dinner without my allergens",
  "Recommend food based on my order history",
];

export function GenieWorkspace({
  user,
  onProfile,
  onSignOut,
}: {
  user: User;
  onProfile: () => void;
  onSignOut: (notice?: string) => void;
}) {
  const genie = useGenie();

  const [draft, setDraft] = useState("");
  const [accountError, setAccountError] = useState("");
  const [signingOut, setSigningOut] = useState(false);
  const [groupMode, setGroupMode] = useState<"manual" | "collaborative" | null>(null);
  const incomingInvite = useSyncExternalStore(subscribeInviteFragment, readInviteFragment, () => null);
  const collaborativeOpen = groupMode === "collaborative" || (groupMode === null && incomingInvite !== null);
  const [groupLabels, setGroupLabels] = useState<Record<string, string>>({});
  const [groupSplit, setGroupSplit] = useState<GroupApplyResult | null>(null);
  const currentGroupSplit = groupSplit && groupSplitIsCurrent(groupSplit, genie.cart)
    ? groupSplit : null;
  const [mobilePanel, setMobilePanel] =
    useState<"chat" | "history" | "cart">("chat");

  const bottom = useRef<HTMLDivElement>(null);

  const running = genie.workspace?.running_turn;

  const approvalDisabled =
    genie.loading ||
    genie.busy ||
    !!genie.pending ||
    !!running ||
    signingOut;

  const disabled = approvalDisabled || !!genie.budgetQuote;

  useEffect(() => {
    bottom.current?.scrollIntoView({
      block: "end",
      behavior: "smooth",
    });
  }, [genie.turns, genie.events]);

  function send(message: string) {
    if (disabled || !message.trim()) return;

    setMobilePanel("chat");

    void genie.submit({
      client_request_id: crypto.randomUUID(),
      action: "MESSAGE",
      message: message.trim(),
    });

    setDraft("");
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    send(draft);
  }

  function confirm(
    action: Exclude<TurnRequest["action"], "MESSAGE" | "PREVIEW_CHECKOUT">,
    checkoutId: string,
  ) {
    if (disabled) return;

    void genie.submit({
      client_request_id: crypto.randomUUID(),
      action,
      target_checkout_id: checkoutId,
    });
  }

  async function signOut() {
    setSigningOut(true);
    setAccountError("");

    try {
      await accountApi.logout();
      onSignOut();
    } catch (reason) {
      if (
        reason instanceof ApiError &&
        reason.code === "REVOCATION_UNVERIFIED"
      ) {
        onSignOut(reason.message);
      } else {
        setAccountError(readableError(reason));
      }
    } finally {
      setSigningOut(false);
    }
  }

  return (
    <main className="genie-app">
      <header className="workspace-header">
        <div className="workspace-brand">
          <span className="brand-mark" aria-hidden="true">T</span>
          <strong>Twiggy Genie</strong>
        </div>

        <div className="header-location">
          <span>Delivering to</span>
          <strong>{user.profile.city}</strong>
        </div>

        <div className="header-actions">
          <button
            disabled={disabled}
            onClick={onProfile}
          >
            Preferences
          </button>
          <button
            disabled={signingOut || genie.busy}
            onClick={signOut}
          >
            Sign out
          </button>
        </div>
      </header>

      <nav className="mobile-navigation" aria-label="Workspace panels">
        <button
          aria-pressed={mobilePanel === "history"}
          onClick={() => setMobilePanel("history")}
        >
          Chats
        </button>
        <button
          aria-pressed={mobilePanel === "chat"}
          onClick={() => setMobilePanel("chat")}
        >
          Genie
        </button>
        <button
          aria-pressed={mobilePanel === "cart"}
          onClick={() => setMobilePanel("cart")}
        >
          Cart ({genie.cart?.items.length ?? 0})
        </button>
      </nav>


      {(genie.error || accountError) && (
        <div className="workspace-error" role="alert">
          {genie.error || accountError}
        </div>
      )}

      {genie.budgetQuote && (
        <div className="workspace-warning" role="alert">
          <strong>This exceeds your current budget.</strong>
          <p>
            Authorized budget: {formatMoney(genie.budgetQuote.original_budget_paise)}
          </p>
          <p>
            New cart total: {formatMoney(genie.budgetQuote.proposed_total_paise)}
          </p>
          <p>Would you like to continue?</p>

          <button
            disabled={approvalDisabled}
            onClick={() => void genie.approveBudget("exact")}
          >
            Yes, approve this total
          </button>

          {genie.budgetQuote.allow_up_to_2000 && (
            <button
              disabled={approvalDisabled}
              onClick={() => void genie.approveBudget("up_to_2000")}
            >
              Approve additions up to INR 2,000
            </button>
          )}

          <button
            disabled={approvalDisabled}
            onClick={genie.declineBudget}
          >
            No, keep my cart unchanged
          </button>
        </div>
      )}

      <div className={`workspace-grid mobile-${mobilePanel}`}>
        <aside className="history-panel">
          <button
            className="new-chat"
            disabled={disabled}
            onClick={() => {
              void genie.newConversation();
              setMobilePanel("chat");
            }}
          >
            + New conversation
          </button>

          <h2>Recent conversations</h2>

          <div className="history-list">
            {genie.conversations.map((conversation) => (
              <button
                key={conversation.id}
                className={
                  genie.activeId === conversation.id
                    ? "history-active"
                    : ""
                }
                disabled={disabled}
                onClick={() => {
                  void genie.selectConversation(conversation.id);
                  setMobilePanel("chat");
                }}
              >
                {conversation.title}
              </button>
            ))}

            {genie.conversations.length === 0 && (
              <p className="muted">Start a conversation with Genie.</p>
            )}
          </div>

          <div className="profile-summary">
            <strong>Your preferences</strong>
            <span>Diet: {user.profile.diet}</span>
            <span>Budget: {formatMoney(user.profile.budget * 100)}</span>
            <span>
              Allergens: {user.profile.allergens.join(", ") || "None set"}
            </span>
            <button className="text-button profile-personalized" type="button"
              disabled={disabled}
              onClick={() => send("Recommend food based on my order history")}>
              Personalized recommendations
            </button>
          </div>
        </aside>

        <section className="conversation-panel">
          <div className="conversation-header">
            <div>
              <h1>Genie</h1>
              <p>Your food ordering assistant</p>
            </div>
            <div className="conversation-actions">
              <button className="group-launch" type="button"
                disabled={disabled || !genie.cart}
                onClick={() => setGroupMode("collaborative")}>
                Group order
              </button>
              <button className="text-button"
                disabled={genie.busy}
                onClick={() => void genie.reload()}>
                Refresh
              </button>
            </div>
          </div>


          {genie.pending && (
            <div className="workspace-warning" role="status">
              Submission outcome is not yet verified.
              <button
                disabled={genie.busy}
                onClick={() => void genie.retrySubmission()}
              >
                Retry same request safely
              </button>
            </div>
          )}

          {running && !genie.busy && !genie.loading && (
            <div className="workspace-warning">
              A conversation is still running.
              <button onClick={() => void genie.reload()}>
                Resume
              </button>
            </div>
          )}

          <div className="chat-scroll" aria-live="polite">
            {genie.loading && genie.turns.length === 0 ? (
              <p className="muted">Loading your workspace...</p>
            ) : genie.turns.length === 0 ? (
              <div className="welcome">
                <div className="welcome-symbol" aria-hidden="true">G</div>
                <h2>What are you craving?</h2>
                <p>
                  Tell Genie what you want to eat, your budget,
                  dietary preferences or delivery time.
                </p>

                <div className="suggestions">
                  {suggestions.map((suggestion) => (
                    <button
                      key={suggestion}
                      disabled={disabled}
                      onClick={() => send(suggestion)}
                    >
                      {suggestion}
                      <span aria-hidden="true">↗</span>
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              genie.turns.map((turn) => (
                <ChatTurn
                  key={turn.id}
                  turn={turn}
                  events={genie.events[turn.id] ?? []}
                  disabled={disabled}
                  onLoadActivity={() => void genie.loadActivity(turn)}
                  onSelectDish={(turnId, searchCallId, dishId) => {
                    setMobilePanel("cart");
                    void genie.addRecommendation(
                      turnId,
                      searchCallId,
                      dishId,
                    );
                  }}
                />
              ))
            )}

            {genie.busy && (
              <div className="activity-indicator" role="status">
                <span />
                Genie is processing...
              </div>
            )}

            <div ref={bottom} />
          </div>

          <div className="composer-container">
            <form className="composer" onSubmit={submit}>
              <textarea
                aria-label="Message Genie"
                placeholder="Ask Genie to find, order or track food..."
                rows={2}
                maxLength={4000}
                disabled={disabled}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (
                    event.key === "Enter" &&
                    !event.shiftKey &&
                    !event.nativeEvent.isComposing
                  ) {
                    event.preventDefault();
                    send(draft);
                  }
                }}
              />

              <button type="submit" disabled={disabled || !draft.trim()}>
                Send
              </button>
            </form>

            <small>
              Simulated food ordering. Review your selections before confirming.
            </small>
          </div>
        </section>

        <aside className="commerce-panel">
          <CartPanel
            cart={genie.cart}
            checkout={genie.workspace?.checkout ?? null}
            activeId={genie.activeId}
            disabled={disabled}
            onQuantity={(id, quantity) =>
              void genie.updateQuantity(id, quantity)}
            onClear={() => {
              if (window.confirm("Clear your current cart?")) {
                void genie.clearCart();
              }
            }}
            onPreview={() => {
              setMobilePanel("chat");
              void genie.submit({
                client_request_id: crypto.randomUUID(),
                action: "PREVIEW_CHECKOUT",
              });
            }}
            onConfirm={confirm}
            onOpenConversation={(id) => {
              void genie.selectConversation(id);
              setMobilePanel("chat");
            }}
          />

          {currentGroupSplit && <GroupBillSummary split={currentGroupSplit} labels={groupLabels} />}
          <OrdersPanel
            orders={genie.workspace?.orders ?? []}
            onRefresh={() => void genie.reload()}
          />
        </aside>
      </div>
      {collaborativeOpen && (
        <CollaborativeGroupPanel
          user={user}
          cart={genie.cart}
          disabled={disabled}
          incomingInvite={incomingInvite}
          onInviteHandled={() => {
            setGroupMode("collaborative");
            clearInviteFragment();
          }}
          onClose={() => {
            clearInviteFragment();
            setGroupMode(null);
          }}
          onManual={() => {
            clearInviteFragment();
            setGroupMode("manual");
          }}
          onPreferences={() => {
            clearInviteFragment();
            setGroupMode(null);
            onProfile();
          }}
          onApplied={(result, labels) => {
            setGroupSplit(result);
            setGroupLabels(labels);
            clearInviteFragment();
            setGroupMode(null);
            setMobilePanel("cart");
            void genie.reload();
          }}
          onRefresh={genie.reload}
        />
      )}
      {groupMode === "manual" && (
        <GroupOrderPanel
          profile={user.profile}
          cart={genie.cart}
          disabled={disabled}
          onClose={() => setGroupMode(null)}
          onPreferences={() => {
            setGroupMode(null);
            onProfile();
          }}
          onApplied={(result) => {
            setGroupSplit(result);
            setGroupLabels({});
            setGroupMode(null);
            setMobilePanel("cart");
            void genie.reload();
          }}
          onRefresh={genie.reload}
        />
      )}
    </main>
  );
}
