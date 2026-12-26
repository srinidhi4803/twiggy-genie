"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { z } from "zod";

import { ApiError, readableError, type User } from "@/lib/api";
import { formatMoney, type Cart } from "@/lib/genie-contracts";
import { groupSplitIsCurrent, type GroupApplyResult, type GroupPlan } from "@/lib/group-order";
import {
  allMembersReady,
  collaborativeApi,
  collaborativePlanIsCurrent,
  invitationUrl,
  isSharedChatRoom,
  memberLabel,
  memberUpdateSchema,
  parseInviteInput,
  roomBillLabels,
  roomSettingsSchema,
  type InviteGrant,
  type MemberPreferences,
  type MemberUpdate,
  type RoomMember,
  type RoomSettings,
  type RoomSummary,
  type RoomView,
} from "@/lib/collaborative-groups";

import { BillRows } from "./group-order-panel";
import { ChatLobby } from "./group-chat";

const allergens = [
  ["peanut", "Peanuts"], ["tree_nut", "Tree nuts"], ["dairy", "Dairy"],
  ["egg", "Egg"], ["soy", "Soy"], ["gluten", "Gluten"], ["shellfish", "Shellfish"],
] as const;

function errorMessage(reason: unknown) {
  return reason instanceof z.ZodError
    ? reason.issues[0]?.message || "Check your group preferences."
    : readableError(reason);
}

const num = (value: string) => value.trim() === "" ? null : Number(value);
const str = (value: number | null) => value === null ? "" : String(value);

function SettingsForm({
  initial, disabled, onDirty, onSave,
}: {
  initial: RoomSettings;
  disabled: boolean;
  onDirty: () => void;
  onSave: (settings: RoomSettings) => Promise<void>;
}) {
  const [draft, setDraft] = useState({
    title: initial.title, budget: str(initial.budget), eta: str(initial.max_eta_minutes),
    split: initial.split_mode,
  });
  const [error, setError] = useState("");
  function change(patch: Partial<typeof draft>) {
    onDirty();
    setError("");
    setDraft((old) => ({ ...old, ...patch }));
  }
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const parsed = roomSettingsSchema.safeParse({
      title: draft.title, budget: num(draft.budget), max_eta_minutes: num(draft.eta),
      split_mode: draft.split,
    });
    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message || "Check the group settings.");
      return;
    }
    setError("");
    await onSave(parsed.data);
  }
  return (
    <form className="collab-form" onSubmit={(event) => void save(event)}>
      <fieldset className="group-form-fields" disabled={disabled}>
        <div className="group-field-grid collab-settings-grid">
          <label className="field">Group name
            <input required maxLength={80} value={draft.title} onChange={(e) => change({ title: e.target.value })}/>
          </label>
          <label className="field">Total budget (₹)
            <input type="number" min={1} max={21474836} step={1} value={draft.budget}
              placeholder="Saved budget" onChange={(e) => change({ budget: e.target.value })}/>
          </label>
          <label className="field">Delivery within (min)
            <input type="number" min={1} max={240} step={1} value={draft.eta}
              placeholder="Any" onChange={(e) => change({ eta: e.target.value })}/>
          </label>
          <label className="field">Bill split
            <select value={draft.split} onChange={(e) => change({ split: e.target.value === "equal" ? "equal" : "by_item" })}>
              <option value="by_item">By item cost</option><option value="equal">Equal shares</option>
            </select>
          </label>
        </div>
        {error && <p className="form-error" role="alert">{error}</p>}
        <button className="secondary-button collab-small" type="submit">Save group settings</button>
      </fieldset>
    </form>
  );
}

function PreferencesForm({
  initial, disabled, self, onDirty, onSave,
}: {
  initial: MemberPreferences;
  disabled: boolean;
  self: RoomMember;
  onDirty: () => void;
  onSave: (prefs: MemberUpdate) => Promise<void>;
}) {
  const [draft, setDraft] = useState<{
    dish_query: string; meal_type: string; diet: string; allergens: string[];
    quantity: string; budget: string; spice_min: string; spice_max: string;
  }>({
    dish_query: initial.dish_query ?? "",
    meal_type: initial.meal_type ?? "",
    diet: initial.diet ?? "",
    allergens: initial.allergens,
    quantity: String(initial.quantity),
    budget: str(initial.budget),
    spice_min: str(initial.spice_min),
    spice_max: str(initial.spice_max),
  });
  const [error, setError] = useState("");
  function change(patch: Partial<typeof draft>) {
    onDirty();
    setError("");
    setDraft((old) => ({ ...old, ...patch }));
  }

  async function save(ready: boolean) {
    const parsed = memberUpdateSchema.safeParse({
      dish_query: draft.dish_query.trim() || null,
      meal_type: draft.meal_type || null,
      diet: draft.diet || null,
      allergens: draft.allergens,
      quantity: Number(draft.quantity),
      budget: num(draft.budget),
      spice_min: num(draft.spice_min),
      spice_max: num(draft.spice_max),
      ready,
    });
    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message || "Check your preferences.");
      return;
    }
    setError("");
    await onSave(parsed.data);
  }
  return (
    <form className="collab-form" onSubmit={(event) => { event.preventDefault(); void save(true); }}>
      <p className="group-note">
        Effective saved requirements: {self.effective_diet ?? "Unknown"} ·
        {" "}{self.effective_allergens?.join(", ") || "No exclusions"} ·
        {" "}{self.effective_budget === null ? "Budget unavailable" : formatMoney(self.effective_budget * 100)}.
        Your saved restrictions cannot be removed here.
      </p>
      <fieldset className="group-form-fields" disabled={disabled}>
        <div className="group-field-grid">
          <label className="field">Dish (optional)
            <input value={draft.dish_query} maxLength={120} placeholder="e.g. Masala dosa"
              onChange={(e) => change({ dish_query: e.target.value })}/>
          </label>
          <label className="field">Meal type
            <select value={draft.meal_type} onChange={(e) => change({ meal_type: e.target.value })}>
              <option value="">Any meal</option>
              {["breakfast", "lunch", "dinner", "snack", "dessert"].map((meal) =>
                <option key={meal} value={meal}>{meal}</option>)}
            </select>
          </label>
          <label className="field">Additional diet restriction
            <select value={draft.diet} onChange={(e) => change({ diet: e.target.value })}>
              <option value="">Use saved diet</option>
              <option value="veg">Vegetarian</option><option value="jain">Jain</option>
              <option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian allowed</option>
            </select>
          </label>
          <label className="field">Servings
            <input required type="number" min={1} max={100} step={1} value={draft.quantity}
              onChange={(e) => change({ quantity: e.target.value })}/>
          </label>
          <label className="field">Personal budget cap (₹)
            <input type="number" min={1} max={21474836} step={1} value={draft.budget}
              placeholder="Use saved budget" onChange={(e) => change({ budget: e.target.value })}/>
          </label>
          {(["spice_min", "spice_max"] as const).map((key) => (
            <label className="field" key={key}>
              {key === "spice_min" ? "Minimum spice" : "Maximum spice"}
              <select value={draft[key]} onChange={(e) => change({ [key]: e.target.value })}>
                <option value="">Any</option>
                {[0, 1, 2, 3, 4, 5].map((level) => <option key={level} value={level}>{level}/5</option>)}
              </select>
            </label>
          ))}
        </div>
        <fieldset className="group-allergens">
          <legend>Additional allergen exclusions</legend>
          <div className="choice-grid">
            {allergens.map(([code, label]) => {
              const checked = draft.allergens.includes(code);
              return <label key={code} className={`choice${checked ? " selected" : ""}`}>
                <input type="checkbox" checked={checked} onChange={(e) => change({
                  allergens: e.target.checked ? [...draft.allergens, code] : draft.allergens.filter((a) => a !== code),
                })}/>{label}
              </label>;
            })}
          </div>
        </fieldset>
        {error && <p className="form-error" role="alert">{error}</p>}
        <div className="collab-actions">
          <button type="button" className="secondary-button collab-small" onClick={() => void save(false)}>Save as draft</button>
          <button type="submit" className="primary-button collab-small">Save and mark ready</button>
        </div>
      </fieldset>
    </form>
  );
}

function Members({ room, disabled, onRemove }: {
  room: RoomView;
  disabled: boolean;
  onRemove: (id: string) => void;
}) {
  return (
    <div className="collab-members">
      {room.members.map((member, index) => (
        <div className="collab-member" key={member.user_id}>
          <span className="collab-avatar" aria-hidden="true">{memberLabel(member, index).slice(0, 1).toUpperCase()}</span>
          <div className="collab-member-info">
            <strong>{memberLabel(member, index)}{member.is_self ? " (you)" : ""}</strong>
            <small>{member.role === "owner" ? "Organizer" : "Participant"}
              {member.preferences && ` · ${member.preferences.quantity} serving(s)`}
            </small>
            {member.preferences && <small>
              {member.preferences.dish_query || member.preferences.meal_type || "Any meal"}
              {" · "}{member.effective_diet || "Unknown diet"}
              {" · "}{member.effective_allergens?.join(", ") || "No exclusions"}
              {member.effective_budget !== null && ` · Cap ${formatMoney(member.effective_budget * 100)}`}
              {member.preferences.spice_min !== null && ` · Spice ≥${member.preferences.spice_min}`}
              {member.preferences.spice_max !== null && ` · Spice ≤${member.preferences.spice_max}`}
            </small>}
          </div>
          <div className="collab-member-actions">
            <span className={`collab-status ${member.ready ? "collab-ready" : ""}`}>{member.ready ? "Ready" : "Not ready"}</span>
            {room.role === "owner" && member.role !== "owner" && room.status === "OPEN" && room.chat_phase !== "CHAT" &&
              <button type="button" className="text-button" disabled={disabled}
                onClick={() => onRemove(member.user_id)}>Remove</button>}
          </div>
        </div>
      ))}
    </div>
  );
}

type SharedInvite = InviteGrant & { url: string };

export function CollaborativeGroupPanel({
  user, cart, disabled, incomingInvite, onInviteHandled, onClose, onManual,
  onPreferences, onApplied, onRefresh, initialRoom, onOpenChat,
}: {
  user: User;
  cart: Cart | null;
  disabled: boolean;
  incomingInvite: string | null;
  onInviteHandled: () => void;
  onClose: () => void;
  onManual: () => void;
  onPreferences: () => void;
  onApplied: (result: GroupApplyResult, labels: Record<string, string>) => void;
  onRefresh: () => Promise<void>;
  initialRoom?: RoomView | null;
  onOpenChat: (room: RoomView) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const review = useRef<HTMLElement>(null);
  const active = useRef(false);
  const epoch = useRef(0);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [syncWarning, setSyncWarning] = useState("");
  const [notice, setNotice] = useState("");
  const [rooms, setRooms] = useState<RoomSummary[]>([]);
  const [room, setRoom] = useState<RoomView | null>(initialRoom ?? null);
  const [title, setTitle] = useState("Group order");
  const [groupBudget, setGroupBudget] = useState("1000");
  const [personalBudget, setPersonalBudget] = useState("500");
  const [expectedMembers, setExpectedMembers] = useState("2");
  const [inviteInput, setInviteInput] = useState("");
  const [invite, setInvite] = useState<SharedInvite | null>(null);
  const [plan, setPlan] = useState<GroupPlan | null>(null);
  const [planVersion, setPlanVersion] = useState(0);
  const [expiresAt, setExpiresAt] = useState(0);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [memberDirty, setMemberDirty] = useState(false);

  useEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal();
    return () => { if (element?.open) element.close(); };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const started = epoch.current;
    void collaborativeApi.list(controller.signal).then((result) => {
      if (!controller.signal.aborted && epoch.current === started) setRooms(result);
    }).catch((reason) => {
      if (!controller.signal.aborted && epoch.current === started) setError(errorMessage(reason));
    });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (plan) review.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [plan]);

  const currentId = room?.id;

  // Poll only the open room, never submit model calls or write operations.
  // A mutation bumps the epoch so an older read cannot overwrite its result.
  useEffect(() => {
    if (!currentId) return;
    const controller = new AbortController();
    let polling = false;
    const timer = window.setInterval(() => {
      if (active.current || polling) return;
      polling = true;
      const started = epoch.current;
      void collaborativeApi.get(currentId, controller.signal).then((updated) => {
        if (!controller.signal.aborted && epoch.current === started && !active.current) {
          if (isSharedChatRoom(updated)) { onOpenChat(updated); return; }
          setRoom(updated);
          setSyncWarning("");
        }
      }).catch((reason) => {
        if (!controller.signal.aborted && epoch.current === started) {
          setSyncWarning(reason instanceof ApiError && reason.status === 404
            ? "You no longer have access to this room. Return to your groups."
            : "Room refresh failed. Refresh before planning or staging.");
        }
      }).finally(() => { polling = false; });
    }, 4000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [currentId, onOpenChat]);

  function discardPlan() {
    setPlan(null);
    setPlanVersion(0);
    setExpiresAt(0);
  }

  function enter(updated: RoomView) {
    if (isSharedChatRoom(updated)) { onOpenChat(updated); return; }
    setRoom(updated);
    setInvite(null);
    setSyncWarning("");
    setSettingsDirty(false);
    setMemberDirty(false);
    discardPlan();
  }

  async function run(task: () => Promise<void>) {
    if (active.current) return;
    active.current = true;
    epoch.current += 1;
    setWorking(true);
    setError("");
    setNotice("");
    try {
      await task();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      active.current = false;
      setWorking(false);
    }
  }

  function saveInvite(grant: InviteGrant) {
    setInvite({ ...grant, url: invitationUrl(window.location.origin, grant.invite_token) });
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void run(async () => {
      const result = await collaborativeApi.createChat({ title, budget: Number(groupBudget), personal_budget: Number(personalBudget), expected_members: Number(expectedMembers), max_eta_minutes: 60, split_mode: "by_item" });
      enter(result.group);
      saveInvite(result.invite);
      setNotice("Group created. Share the invitation with your participants.");
    });
  }

  function join(value: string, fromLink = false) {
    const invitation = parseInviteInput(value, window.location.origin);
    if (!invitation) {
      setError("Enter a valid invitation link for this Twiggy Genie instance.");
      return;
    }
    void run(async () => {
      const updated = await collaborativeApi.join(invitation);
      enter(updated);
      setInviteInput("");
      if (fromLink || incomingInvite) onInviteHandled();
      setNotice("You joined the group. Set your personal budget and mark yourself ready.");
    });
  }

  function backToRooms() {
    if (active.current) return;
    void run(async () => {
      setRoom(null);
      setInvite(null);
      setSyncWarning("");
      discardPlan();
      setRooms(await collaborativeApi.list());
    });
  }

  const self = room?.members.find((member) => member.is_self && member.user_id === user.user_id);
  const owner = room?.role === "owner";
  const open = room?.status === "OPEN";
  const visibleInvite = invite && room && open && invite.group_id === room.id &&
    room.invite_expires_at !== null &&
    Date.parse(room.invite_expires_at) === Date.parse(invite.expires_at) ? invite : null;
  const stale = !!plan && !!room && (!collaborativePlanIsCurrent(room, plan, planVersion, cart)
    || settingsDirty || memberDirty || !!syncWarning);
  const canPlan = owner && open && !!room && !!self && allMembersReady(room) &&
    !settingsDirty && !memberDirty && !working && !disabled && !syncWarning &&
    !!cart && cart.items.length === 0;
  const staged = room?.staged_result;
  const currentStaged = staged && groupSplitIsCurrent(staged, cart);

  function refreshRoom() {
    if (!room) return;
    void run(async () => {
      const updated = await collaborativeApi.get(room.id);
      if (isSharedChatRoom(updated)) { onOpenChat(updated); return; }
      setRoom(updated);
      setSyncWarning("");
      if (updated.version !== room.version) discardPlan();
    });
  }

  function planRoom() {
    if (!room || !canPlan) return;
    const id = room.id;
    const version = room.version;
    discardPlan();
    void run(async () => {
      const result = await collaborativeApi.plan(id);
      setPlan(result);
      setPlanVersion(version);
      if (result.status === "READY") setExpiresAt(Date.now() + result.expires_in_seconds * 1000);
    });
  }

  function stage() {
    if (!room || !canPlan || plan?.status !== "READY" || stale) return;
    if (Date.now() >= expiresAt) {
      discardPlan();
      setError("The reviewed plan expired. Build a new plan.");
      return;
    }
    const id = room.id;
    const token = plan.group_plan_token;
    const labels = roomBillLabels(room);
    // A network error can occur after the atomic mutation commits. Retire the
    // token locally before sending; never automatically retry a stage request.
    discardPlan();
    void run(async () => {
      let applied: GroupApplyResult;
      try {
        applied = await collaborativeApi.apply(id, token);
      } catch (reason) {
        await onRefresh().catch(() => undefined);
        try {
          setRoom(await collaborativeApi.get(id));
        } catch {
          setSyncWarning("Unable to refresh the group. Review your cart before continuing.");
        }
        setError(reason instanceof ApiError && reason.status < 500
          ? reason.message : "Staging could not be verified. Review the cart; do not retry the old plan.");
        return;
      }
      onApplied(applied, labels);
    });
  }

  return (
    <dialog ref={dialog} className="group-order-dialog collab-dialog" aria-labelledby="collab-title"
      onCancel={(event) => { event.preventDefault(); if (!active.current) onClose(); }}>
      <header className="group-order-header">
        <div>
          <h2 id="collab-title">Group ordering</h2>
          <p>Invite your group. Everyone chooses their own requirements.</p>
        </div>
        <button type="button" className="group-close" disabled={working} onClick={onClose}>Close</button>
      </header>
      <div className="group-order-scroll">
        {incomingInvite && <section className="collab-incoming" aria-label="Group invitation">
          <strong>You have a group invitation</strong>
          <p className="group-note">Join as {user.email ?? "your account"}. The organizer will see your email and food preferences.</p>
          <div className="collab-actions">
            <button className="primary-button collab-small" type="button" disabled={working}
              onClick={() => join(incomingInvite, true)}>Join invited group</button>
            <button className="secondary-button collab-small" type="button" disabled={working}
              onClick={onInviteHandled}>Decline</button>
          </div>
        </section>}
        {error && <p className="form-error" role="alert">{error}</p>}
        {syncWarning && <p className="form-error" role="alert">{syncWarning}</p>}
        {notice && <p className="form-success" role="status">{notice}</p>}
        {working && <p className="group-note" role="status">Working…</p>}

        {!room ? <>
          <div className="collab-start-grid">
            <section className="collab-section">
              <h3>Create a group</h3>
              <p className="group-note">Your account owns the cart and delivery address.</p>
              <form onSubmit={create}>
                <label className="field">Group name
                  <input value={title} maxLength={80} required onChange={(e) => setTitle(e.target.value)} disabled={working}/>
                </label>
                <label className="field">Group budget (₹)<input type="number" min="1" max="21474836" required value={groupBudget} onChange={e => setGroupBudget(e.target.value)} disabled={working}/></label>
                <label className="field">Your personal budget (₹)<input type="number" min="1" max={groupBudget} required value={personalBudget} onChange={e => setPersonalBudget(e.target.value)} disabled={working}/></label>
                <label className="field">Participants including you<input type="number" min="2" max="20" required value={expectedMembers} onChange={e => setExpectedMembers(e.target.value)} disabled={working}/></label>
                <button type="submit" className="primary-button" disabled={working || !title.trim()}>Create and invite</button>
              </form>
            </section>
            <section className="collab-section">
              <h3>Join a group</h3>
              <p className="group-note">Paste the invitation sent by the organizer.</p>
              <form onSubmit={(event) => { event.preventDefault(); join(inviteInput); }}>
                <label className="field">Invitation link
                  <input value={inviteInput} onChange={(e) => setInviteInput(e.target.value)}
                    placeholder="Paste invitation" required maxLength={2048} disabled={working} autoComplete="off"/>
                </label>
                <button type="submit" className="secondary-button" disabled={working || !inviteInput.trim()}>Join group</button>
              </form>
            </section>
          </div>
          <div className="group-section-heading">
            <h3>Your groups</h3>
            <button className="text-button" type="button" disabled={working}
              onClick={() => void run(async () => setRooms(await collaborativeApi.list()))}>Refresh</button>
          </div>
          {rooms.length === 0 && <p className="group-note">No active groups yet.</p>}
          <div className="collab-room-list">
            {rooms.map((item) => (
              <button type="button" key={item.id} className="collab-room-link" disabled={working}
                onClick={() => void run(async () => enter(await collaborativeApi.get(item.id)))}>
                <span><strong>{item.title}</strong><small>{item.role === "owner" ? "Organizer" : "Participant"}</small></span>
                <span className="collab-status">{item.status === "STAGED" ? "Staged" : "Open"}</span>
              </button>
            ))}
          </div>
          <div className="collab-manual">
            <span>Ordering for others without inviting them?</span>
            <button type="button" className="text-button" disabled={working || disabled} onClick={onManual}>Plan manually</button>
          </div>
        </> : <>
          <div className="collab-room-heading">
            <button type="button" className="text-button" onClick={backToRooms} disabled={working}>← Your groups</button>
            <button type="button" className="text-button" onClick={refreshRoom} disabled={working}>Refresh</button>
          </div>
          <section className="collab-room-banner">
            <div><h3>{room.title}</h3><span className="group-note">{room.members.length} people · {room.members.filter((m) => m.ready).length} ready</span></div>
            <span className="collab-status">{room.status === "OPEN" ? "Open" : room.status === "STAGED" ? "Staged" : "Closed"}</span>
            <div className="collab-delivery">
              <small>Delivery to organizer</small>
              <strong>{room.delivery_city}</strong>
              {owner && <span>{room.delivery_address}</span>}
              {owner && room.owner_budget !== null && <small>Saved account budget: {formatMoney(room.owner_budget * 100)}</small>}
            </div>
          </section>

          {owner && open && room.chat_phase !== "CHAT" && <section className="collab-section">
            <div className="group-section-heading">
              <h3>Invite participants</h3>
              {room.invite_expires_at && <span>Invitation available</span>}
            </div>
            {visibleInvite ? <>
              <label className="field">Shareable invitation
                <input readOnly value={visibleInvite.url} onFocus={(e) => e.target.select()} aria-label="Shareable group invitation"/>
              </label>
              <div className="collab-actions">
                <button type="button" className="primary-button collab-small" disabled={working}
                  onClick={() => void run(async () => {
                    if (Date.now() >= Date.parse(visibleInvite.expires_at)) {
                      setError("Invitation expired. Generate a fresh link.");
                      return;
                    }
                    try {
                      await navigator.clipboard.writeText(visibleInvite.url);
                      setNotice("Invitation copied.");
                    } catch {
                      setNotice("Select and copy the invitation link manually.");
                    }
                  })}>Copy link</button>
                <button type="button" className="text-button" disabled={working}
                  onClick={() => void run(async () => {
                    setInvite(null); discardPlan();
                    const grant = await collaborativeApi.invite(room.id);
                    saveInvite(grant); setRoom(await collaborativeApi.get(room.id));
                  })}>New link</button>
              </div>
              <p className="group-note">Expires {new Date(visibleInvite.expires_at).toLocaleString()}. Anyone with the link can request to join using an account.</p>
            </> : <button type="button" className="secondary-button collab-small" disabled={working}
              onClick={() => void run(async () => {
                discardPlan();
                const grant = await collaborativeApi.invite(room.id);
                saveInvite(grant); setRoom(await collaborativeApi.get(room.id));
              })}>Generate invitation link</button>}
            {room.invite_expires_at && <button type="button" className="text-button collab-danger" disabled={working}
              onClick={() => void run(async () => {
                setInvite(null); discardPlan(); setRoom(await collaborativeApi.revoke(room.id));
                setNotice("Invitation revoked. Joined participants remain in the group.");
              })}>Revoke link</button>}
          </section>}

          <section className="collab-section">
            <div className="group-section-heading"><h3>Participants</h3><span>{room.members.length}/{room.expected_members ?? 20}</span></div>
            <Members room={room} disabled={working} onRemove={(id) => {
              if (!window.confirm("Remove this participant and revoke the current invitation link?")) return;
              void run(async () => {
                discardPlan(); setInvite(null); setRoom(await collaborativeApi.remove(room.id, id));
              });
            }}/>
          </section>

          {room.workflow === "chat" && open && room.chat_phase === "LOBBY" &&
            <ChatLobby key={room.id + JSON.stringify(room.settings) + self?.effective_budget + room.expected_members}
              room={room} disabled={working || disabled || !!syncWarning} onUpdate={updated => {
                epoch.current++;
                if (isSharedChatRoom(updated)) onOpenChat(updated);
                else setRoom(updated);
              }}/>}
          {isSharedChatRoom(room) && <button className="primary-button" type="button"
            onClick={() => onOpenChat(room)}>Open shared conversation</button>}

          {open && room.workflow === "preferences" && self?.preferences && <section className="collab-section">
            <div className="group-section-heading">
              <h3>Your meal preferences</h3>
              <span>{self.ready && !memberDirty ? "Ready" : "Needs confirmation"}</span>
            </div>
            <PreferencesForm key={room.id + JSON.stringify(self.preferences)} initial={self.preferences}
              self={self} disabled={working}
              onDirty={() => { setMemberDirty(true); discardPlan(); }}
              onSave={async (prefs) => {
                discardPlan();
                await run(async () => {
                  setRoom(await collaborativeApi.preferences(room.id, prefs));
                  setMemberDirty(false);
                  setNotice(prefs.ready ? "Your meal preferences are ready." : "Draft saved.");
                });
              }}/>
          </section>}

          {open && owner && room.workflow === "preferences" && <section className="collab-section">
            <div className="group-section-heading"><h3>Group settings</h3></div>
            <SettingsForm key={room.id + JSON.stringify(room.settings)} initial={room.settings} disabled={working}
              onDirty={() => { setSettingsDirty(true); discardPlan(); }}
              onSave={async (settings) => {
                discardPlan();
                await run(async () => {
                  setRoom(await collaborativeApi.settings(room.id, settings)); setSettingsDirty(false);
                  setNotice("Group settings saved.");
                });
              }}/>
            <p className="group-note">One restaurant and the strictest diet and all allergen exclusions across participants. No individual payments.</p>
            {!allMembersReady(room) && <p className="group-note">At least two participants must confirm their current preferences.</p>}
            {(settingsDirty || memberDirty) && <p className="group-note">Save your changes before building a plan.</p>}
            {!!cart?.items.length && <p className="group-note">Your cart must be empty. Review or clear it yourself first.</p>}
            <button className="primary-button" type="button" onClick={planRoom} disabled={!canPlan}>Build group plan</button>
          </section>}

          {plan && owner && open && <section ref={review} className="collab-section collab-plan-review" aria-live="polite">
            <h3>{plan.status === "READY" ? "Review the group allocation" : "Group plan unavailable"}</h3>
            {plan.status === "READY" ? <>
              <div className="group-result-meta"><strong>{plan.restaurant.name}</strong><span>{plan.eta_minutes} min · {plan.restaurant.cuisine}</span></div>
              <BillRows allocations={plan.allocations} labels={roomBillLabels(room)}/>
              <div className="group-bill-total"><strong>Group total</strong><strong>{formatMoney(plan.total_paise)}</strong></div>
              <p className="group-note">Shared exclusions: {plan.constraints_to_carry.allergens.join(", ") || "None"} · Diet: {plan.constraints_to_carry.diet}</p>
              {plan.requires_additional_approval && <p className="group-approval">Above ₹2,000: separate approval is required during checkout.</p>}
              {stale && <p className="form-error" role="alert">The group or cart changed. Build a new plan.</p>}
              <button className="primary-button" type="button" disabled={!canPlan || stale} onClick={stage}>Stage reviewed group in cart</button>
              <p className="group-note">Review is valid up to five minutes. Staging freezes the allocation and does not place an order.</p>
            </> : <>
              <p className="group-note">{plan.message}</p>
              {plan.minimum_required_paise !== null && <p>Minimum feasible total: <strong>{formatMoney(plan.minimum_required_paise)}</strong></p>}
              {plan.status === "BUDGET_APPROVAL_REQUIRED" && <button type="button" className="secondary-button"
                disabled={working || disabled} onClick={onPreferences}>Review account budget</button>}
            </>}
          </section>}

          {room.status === "STAGED" && <section className="collab-section">
            <h3>Group staged</h3>
            <p className="group-note">The organizer controls checkout. If requirements change, clear the cart and plan a new group. This allocation is frozen.</p>
            {owner && staged && <>
              <BillRows allocations={staged.allocations} labels={roomBillLabels(room)}/>
              <div className="group-bill-total"><strong>Original group total</strong><strong>{formatMoney(staged.cart.total_paise)}</strong></div>
              {currentStaged ? <button className="primary-button" type="button" disabled={working || disabled}
                onClick={() => onApplied(staged, roomBillLabels(room))}>Review current cart</button>
                : <p className="group-note">The original split no longer matches the current cart.</p>}
            </>}
          </section>}

          {open && !owner && room.workflow === "preferences" && <p className="group-note">Only the organizer builds the plan, stages the cart and approves checkout. Your own cart is unchanged.</p>}
          <div className="collab-footer">
            {owner && room.status !== "CLOSED" && <button type="button" className="text-button collab-danger" disabled={working}
              onClick={() => {
                if (!window.confirm("Close this room? This will not clear the cart or cancel an order.")) return;
                void run(async () => {
                  const closed = await collaborativeApi.close(room.id); enter(closed);
                  setRoom(null); setRooms(await collaborativeApi.list());
                });
              }}>Close group</button>}
            {!owner && open && <button type="button" className="text-button collab-danger" disabled={working}
              onClick={() => {
                if (!window.confirm("Leave this group?")) return;
                void run(async () => {
                  await collaborativeApi.leave(room.id); setRoom(null); setInvite(null);
                  discardPlan(); setRooms(await collaborativeApi.list());
                });
              }}>Leave group</button>}
            <button type="button" className="text-button" disabled={working || disabled} onClick={onPreferences}>Account preferences</button>
          </div>
        </>}
      </div>
    </dialog>
  );
}
