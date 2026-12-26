"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { z } from "zod";

import { ApiError, readableError, type Profile } from "@/lib/api";
import { formatMoney, type Cart } from "@/lib/genie-contracts";
import {
  groupApi,
  groupRequestSchema,
  participantLabel,
  type GroupAllocation,
  type GroupApplyResult,
  type GroupPlan,
  type GroupRequest,
  type SplitMode,
} from "@/lib/group-order";

const allergens = [
  ["peanut", "Peanuts"],
  ["tree_nut", "Tree nuts"],
  ["dairy", "Dairy"],
  ["egg", "Egg"],
  ["soy", "Soy"],
  ["gluten", "Gluten"],
  ["shellfish", "Shellfish"],
] as const;

const diets = [
  ["", "Shared restrictions"],
  ["veg", "Vegetarian"],
  ["jain", "Jain"],
  ["eggetarian", "Eggetarian"],
  ["nonveg", "Non-vegetarian allowed"],
] as const;

const meals = [
  ["", "Any meal"],
  ["breakfast", "Breakfast"],
  ["lunch", "Lunch"],
  ["dinner", "Dinner"],
  ["snack", "Snack"],
  ["dessert", "Dessert"],
] as const;

type Draft = {
  participant_id: string;
  dish_query: string;
  meal_type: string;
  diet: string;
  allergens: string[];
  quantity: string;
  budget: string;
  spice_min: string;
  spice_max: string;
};

function participant(id: number): Draft {
  return {
    participant_id: `P${id}`,
    dish_query: "",
    meal_type: "",
    diet: "",
    allergens: [],
    quantity: "1",
    budget: "",
    spice_min: "",
    spice_max: "",
  };
}

function numberOrUndefined(value: string) {
  return value.trim() ? Number(value) : undefined;
}

function buildRequest(
  drafts: Draft[],
  budget: string,
  eta: string,
  split: SplitMode,
): GroupRequest {
  return groupRequestSchema.parse({
    participants: drafts.map((person) => ({
      participant_id: person.participant_id,
      dish_query: person.dish_query.trim() || undefined,
      meal_type: person.meal_type || undefined,
      diet: person.diet || undefined,
      allergens: person.allergens,
      quantity: Number(person.quantity),
      budget: numberOrUndefined(person.budget),
      spice_min: numberOrUndefined(person.spice_min),
      spice_max: numberOrUndefined(person.spice_max),
    })),
    budget: numberOrUndefined(budget),
    max_eta_minutes: numberOrUndefined(eta),
    split_mode: split,
  });
}

export function BillRows({ allocations, labels }: {
  allocations: GroupAllocation[];
  labels?: Record<string, string>;
}) {
  return (
    <div className="group-bill-rows">
      {allocations.map(({ participant_id, dish, share_paise }) => (
        <div className="group-bill-row" key={participant_id + ":" + dish.id}>
          <div className="group-bill-food">
            <span className="group-bill-person">{labels?.[participant_id] ?? participantLabel(participant_id)}</span>
            <strong>{dish.name} × {dish.quantity}</strong>
            <small>
              {formatMoney(dish.line_total_paise)} · Spice {dish.spice_level}/5
              {" · "}{dish.eta_minutes} min
            </small>
            <small>Listed allergens: {dish.allergens.join(", ") || "None listed"}</small>
          </div>
          <div className="group-share">
            <strong>{formatMoney(share_paise)}</strong>
            <small>Share</small>
          </div>
        </div>
      ))}
    </div>
  );
}

export function GroupBillSummary({ split, labels }: {
  split: GroupApplyResult;
  labels?: Record<string, string>;
}) {
  return (
    <section className="side-card group-staged-bill">
      <div className="section-heading">
        <h2>Group bill</h2>
        <span className="group-chip">{split.split_mode === "equal" ? "Equal" : "By item"}</span>
      </div>
      <BillRows allocations={split.allocations} labels={labels} />
      <div className="group-bill-total">
        <strong>Total</strong>
        <strong>{formatMoney(split.cart.total_paise)}</strong>
      </div>
      <p className="group-note">
        Informational split for this cart. Editing the cart or placing the order removes this split.
      </p>
    </section>
  );
}

export function GroupOrderPanel({
  profile,
  cart,
  disabled,
  onClose,
  onPreferences,
  onApplied,
  onRefresh,
}: {
  profile: Profile;
  cart: Cart | null;
  disabled: boolean;
  onClose: () => void;
  onPreferences: () => void;
  onApplied: (result: GroupApplyResult) => void;
  onRefresh: () => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const review = useRef<HTMLElement>(null);
  const nextId = useRef(3);
  const active = useRef(false);
  const [drafts, setDrafts] = useState<Draft[]>(() => [participant(1), participant(2)]);
  const [budget, setBudget] = useState(String(Math.floor((cart?.budget_paise ?? profile.budget * 100) / 100)));
  const [eta, setEta] = useState("60");
  const [split, setSplit] = useState<SplitMode>("by_item");
  const [plan, setPlan] = useState<GroupPlan | null>(null);
  const [expiresAt, setExpiresAt] = useState(0);
  const [error, setError] = useState("");
  const [working, setWorking] = useState<"plan" | "apply" | null>(null);

  useEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal();
    return () => {
      if (element?.open) element.close();
    };
  }, []);

  useEffect(() => {
    if (plan) review.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [plan]);

  const hasCartItems = Boolean(cart?.items.length);
  const fieldsDisabled = working !== null || disabled;
  const planStale = plan !== null && (cart?.version !== plan.cart_version || hasCartItems);
  const servings = drafts.reduce((sum, person) => sum + (Number(person.quantity) || 0), 0);

  function edit() {
    setPlan(null);
    setExpiresAt(0);
    setError("");
  }

  function update(id: string, change: Partial<Draft>) {
    edit();
    setDrafts((previous) => previous.map((person) =>
      person.participant_id === id ? { ...person, ...change } : person,
    ));
  }

  function addParticipant() {
    if (drafts.length >= 20) return;
    edit();
    const person = participant(nextId.current++);
    setDrafts((previous) => [...previous, person]);
  }

  function removeParticipant(id: string) {
    if (drafts.length <= 2) return;
    edit();
    setDrafts((previous) => previous.filter((person) => person.participant_id !== id));
  }

  async function requestPlan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active.current || disabled || !cart || hasCartItems) return;
    active.current = true;
    setWorking("plan");
    edit();
    try {
      const request = buildRequest(drafts, budget, eta, split);
      const result = await groupApi.plan(request);
      setPlan(result);
      if (result.status === "READY") {
        setExpiresAt(Date.now() + result.expires_in_seconds * 1000);
      }
    } catch (reason) {
      setError(reason instanceof z.ZodError
        ? reason.issues[0]?.message || "Check the group requirements."
        : readableError(reason));
    } finally {
      active.current = false;
      setWorking(null);
    }
  }

  async function stagePlan() {
    if (active.current || disabled || !cart || plan?.status !== "READY" || planStale) return;
    if (Date.now() >= expiresAt) {
      edit();
      setError("This plan has expired. Build a fresh plan before continuing.");
      return;
    }
    const token = plan.group_plan_token;
    active.current = true;
    setWorking("apply");
    // A staging request can have an uncertain transport outcome. Retire the
    // token locally before submission; never automatically retry it.
    edit();
    let applied: GroupApplyResult | undefined;
    try {
      applied = await groupApi.apply(token);
    } catch (reason) {
      const message = reason instanceof ApiError && reason.status < 500
        ? reason.message
        : "The staging outcome could not be verified. Review your cart before trying again.";
      setError(message);
      await onRefresh().catch(() => undefined);
    } finally {
      active.current = false;
      setWorking(null);
    }
    if (applied) onApplied(applied);
  }

  return (
    <dialog
      ref={dialog}
      className="group-order-dialog"
      aria-labelledby="group-order-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!active.current) onClose();
      }}
    >
      <header className="group-order-header">
        <div>
          <h2 id="group-order-title">Plan a group order</h2>
          <p>One restaurant, everyone’s requirements.</p>
        </div>
        <button type="button" className="group-close" aria-label="Close group planner"
          disabled={working !== null} onClick={onClose}>Close</button>
      </header>
      <div className="group-order-scroll">
        <div className="group-host">
          <div><small>Delivery city</small><strong>{profile.city}</strong></div>
          <div><small>Authorized cart budget</small><strong>{formatMoney(cart?.budget_paise ?? profile.budget * 100)}</strong></div>
          <div><small>Saved diet</small><strong>{profile.diet}</strong></div>
          <div><small>Saved exclusions</small><strong>{profile.allergens.join(", ") || "None set"}</strong></div>
        </div>
        <p className="group-note">
          The strictest diet and every participant’s allergen exclusions apply to all meals.
          The organizer checks out once; bill shares do not collect payments.
        </p>
        {hasCartItems && <p className="form-error" role="alert">
          Your cart already contains items. Review or clear it yourself before staging a group order.
          <button type="button" className="text-button group-inline" onClick={onClose}>Return to workspace</button>
        </p>}
        {error && <p className="form-error" role="alert">{error}</p>}

        <form className="group-order-form" onSubmit={(event) => void requestPlan(event)}>
          <fieldset className="group-form-fields" disabled={fieldsDisabled}>
            <div className="group-section-heading">
              <h3>Group settings</h3>
              <span>{drafts.length} people · {servings} servings</span>
            </div>
            <div className="group-field-grid group-settings">
              <label className="field">
                Group budget (₹)
                <input type="number" min={1} max={21474836} step={1} value={budget}
                  placeholder="Use authorized budget"
                  onChange={(event) => { edit(); setBudget(event.target.value); }} />
              </label>
              <label className="field">
                Delivery within (min)
                <input type="number" min={1} max={240} step={1} value={eta}
                  placeholder="Any time"
                  onChange={(event) => { edit(); setEta(event.target.value); }} />
              </label>
              <label className="field">
                Bill split
                <select value={split} onChange={(event) => {
                  edit(); setSplit(event.target.value === "equal" ? "equal" : "by_item");
                }}>
                  <option value="by_item">By item cost</option>
                  <option value="equal">Equal shares</option>
                </select>
              </label>
            </div>

            <div className="group-section-heading">
              <h3>Participants</h3>
              <button className="text-button" type="button" disabled={drafts.length >= 20}
                onClick={addParticipant}>+ Add person</button>
            </div>
            {drafts.map((person) => (
              <section className="group-person" key={person.participant_id}>
                <div className="group-person-heading">
                  <strong>{participantLabel(person.participant_id)}</strong>
                  <button type="button" className="text-button" disabled={drafts.length <= 2}
                    onClick={() => removeParticipant(person.participant_id)}>Remove</button>
                </div>
                <div className="group-field-grid">
                  <label className="field">
                    Dish (optional)
                    <input type="text" maxLength={120} value={person.dish_query}
                      placeholder="e.g. Masala dosa"
                      onChange={(event) => update(person.participant_id, { dish_query: event.target.value })} />
                  </label>
                  <label className="field">
                    Meal type
                    <select value={person.meal_type} onChange={(event) =>
                      update(person.participant_id, { meal_type: event.target.value })}>
                      {meals.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </label>
                  <label className="field">
                    Dietary preference
                    <select value={person.diet} onChange={(event) =>
                      update(person.participant_id, { diet: event.target.value })}>
                      {diets.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </label>
                  <label className="field">
                    Servings
                    <input type="number" min={1} max={100} step={1} required value={person.quantity}
                      onChange={(event) => update(person.participant_id, { quantity: event.target.value })} />
                  </label>
                  <label className="field">
                    Individual budget (₹)
                    <input type="number" min={1} max={21474836} step={1} value={person.budget}
                      placeholder="No extra limit"
                      onChange={(event) => update(person.participant_id, { budget: event.target.value })} />
                  </label>
                  {(["spice_min", "spice_max"] as const).map((key) => (
                    <label className="field" key={key}>
                      {key === "spice_min" ? "Minimum spice" : "Maximum spice"}
                      <select value={person[key]} onChange={(event) =>
                        update(person.participant_id, { [key]: event.target.value })}>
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
                      const checked = person.allergens.includes(code);
                      return <label className={`choice${checked ? " selected" : ""}`} key={code}>
                        <input type="checkbox" checked={checked} onChange={(event) =>
                          update(person.participant_id, {
                            allergens: event.target.checked
                              ? [...person.allergens, code]
                              : person.allergens.filter((value) => value !== code),
                          })} />
                        {label}
                      </label>;
                    })}
                  </div>
                </fieldset>
              </section>
            ))}
          </fieldset>
          <button className="primary-button group-build" type="submit"
            disabled={fieldsDisabled || !cart || hasCartItems || servings > 100}>
            {working === "plan" ? "Finding eligible meals…" : "Build group plan"}
          </button>
        </form>

        {plan && <section ref={review} className="group-review" aria-live="polite">
          <div className="group-section-heading">
            <h3>{plan.status === "READY" ? "Review your group plan" : "Group plan unavailable"}</h3>
          </div>
          {plan.status === "READY" ? <>
            <div className="group-result-meta">
              <strong>{plan.restaurant.name}</strong>
              <span>{plan.eta_minutes} min · {plan.restaurant.cuisine}</span>
            </div>
            <BillRows allocations={plan.allocations} />
            <div className="group-bill-total">
              <strong>Group total</strong>
              <strong>{formatMoney(plan.total_paise)}</strong>
            </div>
            <p className="group-note">
              Budget: {formatMoney(plan.effective_budget_paise)} · Diet: {plan.constraints_to_carry.diet}
              {" · "}Exclusions: {plan.constraints_to_carry.allergens.join(", ") || "None"}
            </p>
            {plan.requires_additional_approval && <p className="group-approval">
              This exceeds ₹2,000. Checkout will require separate additional approval.
            </p>}
            {planStale && <p className="form-error" role="alert">The cart changed. Build a fresh plan.</p>}
            <button type="button" className="primary-button"
              disabled={fieldsDisabled || planStale} onClick={() => void stagePlan()}>
              Add reviewed group to cart
            </button>
            <p className="group-note">Plan valid for up to five minutes. Staging does not place an order.</p>
          </> : <>
            <p>{plan.message}</p>
            {plan.minimum_required_paise !== null &&
              <div className="group-bill-total">
                <span>Minimum feasible total</span>
                <strong>{formatMoney(plan.minimum_required_paise)}</strong>
              </div>}
            {plan.status === "BUDGET_APPROVAL_REQUIRED" &&
              <button type="button" className="secondary-button" onClick={onPreferences}
                disabled={fieldsDisabled}>Review account budget</button>}
          </>}
        </section>}
        {working === "apply" && <p className="group-note" role="status">Staging the reviewed plan…</p>}
      </div>
    </dialog>
  );
}
