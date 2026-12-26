"use client";

import { useEffect, useRef, useState } from "react";
import { readableError } from "@/lib/api";
import { formatMoney, type Cart } from "@/lib/genie-contracts";
import { collaborativeApi, memberLabel, roomBillLabels, type RoomView } from "@/lib/collaborative-groups";
import { chatApi, type ChatOption, type ChatView, type ChoiceLine } from "@/lib/group-chat";
import { groupSplitIsCurrent, type GroupApplyResult } from "@/lib/group-order";

export function ChatLobby({ room, disabled, onUpdate }: {
  room: RoomView; disabled: boolean; onUpdate: (room: RoomView) => void;
}) {
  const self = room.members.find((m) => m.is_self)!;
  const [budget, setBudget] = useState(String(self.effective_budget ?? ""));
  const [groupBudget, setGroupBudget] = useState(String(room.settings.budget ?? ""));
  const [expected, setExpected] = useState(String(room.expected_members ?? 2));
  const [title, setTitle] = useState(room.title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const owner = room.role === "owner";
  const valid = (v: string) => Number.isInteger(Number(v)) && Number(v) > 0 && Number(v) <= 21_474_836;
  async function run(task: () => Promise<RoomView>) {
    if (busy) return;
    setBusy(true); setError("");
    try { onUpdate(await task()); } catch (e) { setError(readableError(e)); }
    finally { setBusy(false); }
  }
  const changed = Number(budget) !== self.effective_budget || (owner &&
    (Number(groupBudget) !== room.settings.budget || Number(expected) !== room.expected_members || title !== room.title));
  return <section className="collab-section">
    <h3>Group chat lobby</h3>
    <p className="group-note">Group cap {formatMoney((room.settings.budget ?? 0) * 100)} · {room.members.length}/{room.expected_members} joined. Saved diet and allergen exclusions apply automatically.</p>
    {error && <p role="alert" className="form-error">{error}</p>}
    {owner && <>
      <label className="field">Group name<input value={title} maxLength={80} onChange={e => setTitle(e.target.value)} disabled={busy || disabled}/></label>
      <label className="field">Group budget (₹)<input type="number" min="1" value={groupBudget} onChange={e => setGroupBudget(e.target.value)} disabled={busy || disabled}/></label>
      <label className="field">Participants including you<input type="number" min="2" max="20" value={expected} onChange={e => setExpected(e.target.value)} disabled={busy || disabled}/></label>
    </>}
    <label className="field">Your personal budget (₹)<input type="number" min="1" value={budget} onChange={e => setBudget(e.target.value)} disabled={busy || disabled}/></label>
    <div className="collab-actions">
      {owner && <button type="button" className="secondary-button collab-small"
        disabled={busy || disabled || !changed || !valid(groupBudget) || !valid(budget) || Number(budget) > Number(groupBudget) || !title.trim() || !Number.isInteger(Number(expected)) || Number(expected) < 2 || Number(expected) > 20}
        onClick={() => void run(() => collaborativeApi.chatSettings(room.id, { ...room.settings, title, budget: Number(groupBudget), personal_budget: Number(budget), expected_members: Number(expected) }))}>Save group settings</button>}
      <button type="button" className="primary-button collab-small" disabled={busy || disabled || !valid(budget) || Number(budget) > (room.settings.budget ?? 0) ||
        (owner && (Number(groupBudget) !== room.settings.budget || Number(expected) !== room.expected_members || title !== room.title))}
        onClick={() => void run(() => collaborativeApi.lobby(room.id, Number(budget), true))}>{self.ready && !changed ? "Confirm again" : "Save budget and ready"}</button>
      {self.ready && <button type="button" className="text-button" disabled={busy || disabled} onClick={() => void run(() => collaborativeApi.lobby(room.id, self.effective_budget!, false))}>Not ready</button>}
    </div>
    {owner && <button type="button" className="primary-button" disabled={busy || disabled || changed || room.members.length !== room.expected_members || !room.members.every(m => m.ready)}
      onClick={() => void run(() => collaborativeApi.start(room.id))}>Start shared chat</button>}
    {!owner && <p className="group-note">The organizer starts the chat once everyone has confirmed their budget.</p>}
  </section>;
}

export function SharedGroupChat({ room, cart, disabled, onApplied, onReopen, onRefresh, onManage, onShowBill, onExitGroup }: {
  room: RoomView; cart: Cart | null; disabled: boolean;
  onApplied: (result: GroupApplyResult, labels: Record<string, string>) => void;
  onReopen: () => void; onRefresh: () => Promise<void>;
  onManage: () => void; onShowBill: () => void; onExitGroup: () => void;
}) {
  const [chat, setChat] = useState<ChatView | null>(null);
  const [input, setInput] = useState("");
  const [quantity, setQuantity] = useState("1");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [syncError, setSyncError] = useState("");
  const [approvedReview, setApprovedReview] = useState<string | null>(null);
  const active = useRef(false);
  const epoch = useRef(0);
  const ready = useRef(false);
  const bottom = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    ready.current = true;
    let polling = false;
    function poll() {
      if (active.current || polling) return;
      polling = true;
      const started = epoch.current;
      void chatApi.get(room.id, controller.signal).then(result => {
        if (!controller.signal.aborted && !active.current && epoch.current === started) {
          setChat(result); setSyncError("");
        }
      }).catch(e => {
        if (!controller.signal.aborted && epoch.current === started) setSyncError(readableError(e));
      }).finally(() => { polling = false; });
    }
    poll();
    const timer = window.setInterval(poll, 2000);
    return () => { ready.current = false; controller.abort(); window.clearInterval(timer); };
  }, [room.id]);
  const lastMessage = chat?.messages.at(-1)?.id;
  useEffect(() => { bottom.current?.scrollIntoView({ block: "nearest" }); }, [lastMessage]);
  const self = room.members.find(m => m.is_self)!;
  const mine = chat?.people.find(p => p.user_id === self.user_id);
  const names = Object.fromEntries(room.members.map((m, i) => [m.user_id, memberLabel(m, i)]));
  const owner = room.role === "owner";
  const writable = !disabled && !busy && !syncError && chat?.profiles_current && chat.status === "OPEN" && room.status === "OPEN";
  const amount = chat?.total_paise ?? 0;
  const needsBudget = !!cart && amount > cart.budget_paise;
  const reviewKey = String(chat?.version) + ":" + String(cart?.version);
  const approval = approvedReview === reviewKey;
  async function run(task: () => Promise<ChatView>) {
    if (!writable || active.current) return;
    active.current = true; epoch.current++; setBusy(true); setError("");
    try { const result = await task(); if (ready.current) setChat(result); }
    catch (e) {
      if (ready.current) {
        setError(readableError(e));
        try { setChat(await chatApi.get(room.id)); setSyncError(""); }
        catch (refreshError) { setSyncError(readableError(refreshError)); }
      }
    } finally { active.current = false; if (ready.current) setBusy(false); }
  }
  const items = (): ChoiceLine[] => (mine?.items ?? []).map(({ dish }) => ({
    dish_id: dish.id, quantity: dish.quantity, expected_unit_price_paise: dish.price_paise,
  }));
  function select(option: ChatOption) {
    if (!chat) return;
    const lines = items();
    const existing = lines.find(i => i.dish_id === option.dish.id);
    if (existing) existing.quantity += option.dish.quantity;
    else lines.push({ dish_id: option.dish.id, quantity: option.dish.quantity, expected_unit_price_paise: option.dish.price_paise });
    void run(() => chatApi.choose(room.id, chat.version, lines));
  }
  function edit(id: string, delta: number) {
    if (!chat) return;
    const lines = items().map(line => line.dish_id === id ? { ...line, quantity: line.quantity + delta } : line).filter(line => line.quantity > 0);
    void run(() => chatApi.choose(room.id, chat.version, lines));
  }
  function send(ask: boolean) {
    if (!chat || !input.trim() || active.current) return;
    const message = input;
    const askGenie = ask || /^@genie\b/i.test(message.trim());
    const requestedQuantity = askGenie ? Number(quantity) : 1;
    if (!Number.isInteger(requestedQuantity) || requestedQuantity < 1 || requestedQuantity > 100) {
      setError("Choose a quantity between 1 and 100."); return;
    }
    void run(async () => {
      const response = await chatApi.send(room.id, chat.started_at, crypto.randomUUID(), message, askGenie, requestedQuantity);
      setInput(current => current === message ? "" : current);
      return response;
    });
  }
  async function stage() {
    if (!chat || !cart || !writable || !owner || !chat.all_confirmed || cart.items.length || (needsBudget && !approval) || active.current) return;
    active.current = true; epoch.current++; setBusy(true); setError("");
    try {
      const applied = await chatApi.stage(room.id, chat.version, cart.version, amount, approval);
      onApplied(applied, roomBillLabels(room));
    } catch (e) {
      setError(readableError(e));
      await onRefresh().catch(() => undefined);
      try { setChat(await chatApi.get(room.id)); } catch { setSyncError("Refresh the room and cart before continuing."); }
    } finally { active.current = false; if (ready.current) setBusy(false); }
  }
  const status = chat?.placed_at ? "Order placed" : chat?.status === "STAGED" ? "Staged" : chat?.status === "CLOSED" ? "Closed" : chat ? "Live" : "Connecting";
  const staged = room.staged_result;
  const canReviewCheckout = owner && staged !== null && !chat?.placed_at && groupSplitIsCurrent(staged, cart);
  return <>
    <section className="conversation-panel shared-conversation-panel">
      <header className="conversation-header">
        <div><h1>{room.title}</h1><p>Shared group chat · {room.members.length} participants · Delivery to {room.delivery_city}</p></div>
        <div className="conversation-actions">
          <span className="collab-status">{status}</span>
          <button type="button" className="group-launch" disabled={busy} onClick={onManage}>Groups</button>
        </div>
      </header>
      {error && <p role="alert" className="workspace-error">{error}</p>}
      {syncError && <p role="alert" className="workspace-error">Chat refresh failed: {syncError}</p>}
      {chat && chat.status === "OPEN" && !chat.profiles_current &&
        <p role="alert" className="workspace-error">A profile changed. The organizer must reopen the lobby and everyone must reconfirm.</p>}
    {!chat ? <p className="group-note">Loading conversation…</p> : <>
      <div className="chat-scroll shared-chat-messages" role="log" aria-label="Shared messages">
        {!chat.messages.length && <div className="welcome"><div className="welcome-symbol" aria-hidden="true">G</div><h2>What should we order together?</h2><p>Send a message to the group, or ask Genie for a dish or meal category. All selections use the organizer’s delivery city and the shared profile restrictions.</p></div>}
        {chat.messages.map(m => <article key={m.id} className={m.kind === "genie" ? "group-chat-message group-chat-genie" : m.sender_id === self.user_id ? "group-chat-message shared-message-own" : "group-chat-message"}>
          <strong>{m.kind === "genie" ? "Genie · catalogue assistant" : names[m.sender_id ?? ""] ?? "Participant"}</strong>
          <p>{m.text}</p>
          {m.options.map(option => <div className="group-chat-option" key={option.dish.id}>
            <div><strong>{option.dish.name} × {option.dish.quantity}</strong><small>{option.restaurant_name} · {formatMoney(option.dish.line_total_paise)} · {option.dish.eta_minutes} min</small></div>
            <button type="button" className="secondary-button collab-small" disabled={!writable} onClick={() => select(option)}>Add to my choices</button>
          </div>)}
        </article>)}
        <div ref={bottom}/>
      </div>
      <div className="composer-container shared-chat-composer">
        <form className="composer" onSubmit={e => { e.preventDefault(); send(false); }}>
          <textarea rows={2} maxLength={500} aria-label="Shared group message" value={input} onChange={e => setInput(e.target.value)}
            disabled={!writable} placeholder="Message the group, or type @Genie suggest masala dosa"
            onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(false); } }}/>
          <button type="submit" disabled={!writable || !input.trim()}>Send</button>
        </form>
        <div className="shared-composer-actions">
          <label>Food quantity <input type="number" min="1" max="100" value={quantity} onChange={e => setQuantity(e.target.value)} disabled={!writable}/></label>
          <button type="button" className="primary-button collab-small" disabled={!writable || !input.trim() || !Number.isInteger(Number(quantity)) || Number(quantity) < 1 || Number(quantity) > 100} onClick={() => send(true)}>Ask Genie</button>
          <button type="button" className="text-button shared-show-bill" onClick={onShowBill}>My choices &amp; bill</button>
        </div>
      </div>
    </>}
    </section>
    <aside className="commerce-panel shared-group-commerce" aria-label="Group choices and bill">
      <div className="group-section-heading"><h2>Group order</h2><span>{status}</span></div>
      {room.delivery_address && <p className="group-note">Delivery: {room.delivery_address}</p>}
      {(error || syncError) && <p className="form-error shared-mobile-feedback" role="alert">{error || syncError}</p>}
      {!chat ? <p className="group-note">Loading your choices…</p> : <>
      {mine && <div className="collab-section">
        <h3>My choices</h3>
        <p>Selected {formatMoney(mine.total_paise)} / {formatMoney(mine.budget_paise ?? 0)} · Remaining {formatMoney((mine.budget_paise ?? 0) - mine.total_paise)}</p>
        {mine.items.map(({ dish }) => <div key={dish.id} className="group-chat-option">
          <div><strong>{dish.name} × {dish.quantity}</strong><small>{formatMoney(dish.line_total_paise)}</small></div>
          <button className="secondary-button collab-small" type="button" disabled={!writable} onClick={() => edit(dish.id, -1)} aria-label={"Decrease " + dish.name}>−</button>
          <button className="secondary-button collab-small" type="button" disabled={!writable || dish.quantity >= 100} onClick={() => edit(dish.id, 1)} aria-label={"Increase " + dish.name}>+</button>
        </div>)}
        <button type="button" className="primary-button" disabled={!writable || !mine.items.length}
          onClick={() => void run(() => chatApi.ready(room.id, chat.version, !mine.confirmed))}>{mine.confirmed ? "Edit / unconfirm my choices" : "Confirm my choices"}</button>
      </div>}
      <div className="collab-section">
        <h3>Group bill</h3>
        {chat.people.map(p => <div className="group-chat-person" key={p.user_id}>
          <strong>{names[p.user_id] ?? "Participant"} · {p.confirmed ? "Confirmed" : "Choosing"}</strong>
          <small>{p.items.map(i => i.dish.name + " × " + i.dish.quantity).join(", ") || "No selections"}</small>
          <span>{formatMoney(p.share_paise)}{p.budget_paise !== null ? " / " + formatMoney(p.budget_paise) : ""}</span>
        </div>)}
        <div className="group-bill-total"><strong>Group total</strong><strong>{formatMoney(amount)} / {formatMoney(chat.group_budget_paise)}</strong></div>
        {owner && chat.status === "OPEN" && <>
          {!chat.all_confirmed && <p className="group-note">Wait for every participant to confirm their individual choices.</p>}
          {!!cart?.items.length && <p className="group-note">Your personal cart must be empty before staging.</p>}
          {needsBudget && <label className="group-note"><input type="checkbox" checked={approval} onChange={e => setApprovedReview(e.target.checked ? reviewKey : null)} disabled={!writable}/> I authorize the reviewed {formatMoney(amount)} group total for this cart only. My saved account budget will not change.</label>}
          <button type="button" className="primary-button" disabled={!writable || !chat.all_confirmed || !cart || !!cart.items.length || (needsBudget && !approval)}
            onClick={() => void stage()}>Stage reviewed order in my cart</button>
          <p className="group-note">Staging does not place the order. Only you can confirm checkout. Above ₹2,000 requires the existing additional approval.</p>
          <button type="button" className="text-button" disabled={busy || disabled} onClick={onReopen}>Reopen lobby (discard chat and choices)</button>
        </>}
        {chat.placed_at ? <p role="status" className="form-success">The organizer placed the combined order.</p>
          : canReviewCheckout && staged ? <button type="button" className="primary-button" disabled={disabled || busy}
            onClick={() => onApplied(staged, roomBillLabels(room))}>Review organizer checkout</button>
          : !owner && <p className="group-note">Only the organizer can stage and place this group order. Your own cart is unchanged.</p>}
        {owner && chat.status === "STAGED" && !chat.placed_at && !canReviewCheckout &&
          <p className="group-note">The original staged bill is not available in the current cart. Refresh the workspace before checkout.</p>}
      </div>
      {(owner ? chat.status !== "CLOSED" : chat.status === "OPEN") &&
        <button type="button" className="text-button collab-danger" disabled={busy || disabled} onClick={onExitGroup}>
          {owner ? "Close group" : "Leave group"}
        </button>}
    </>}
    </aside>
  </>;
}
