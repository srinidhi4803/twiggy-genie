import assert from "node:assert/strict";
import test from "node:test";

import {
  allMembersReady,
  collaborativePlanIsCurrent,
  invitationUrl,
  inviteFromFragment,
  memberUpdateSchema,
  parseInviteInput,
  roomBillLabels,
  roomSettingsSchema,
  isSharedChatRoom,
  sharedChatRooms,
  roomViewSchema,
} from "../src/lib/collaborative-groups";
import { groupPlanSchema } from "../src/lib/group-order";
import type { Cart } from "../src/lib/genie-contracts";

const ownerId = "550e8400-e29b-41d4-a716-446655440000";
const guestId = "550e8400-e29b-41d4-a716-446655440001";
const groupId = "550e8400-e29b-41d4-a716-446655440002";
const opaque = "A".repeat(43);
const origin = "http://localhost:3000";
const p = {
  dish_query: null, diet: null, meal_type: null, allergens: [],
  quantity: 1, budget: null, spice_min: null, spice_max: null,
};
const settings = { title: "Dinner", budget: 500, max_eta_minutes: 60, split_mode: "equal" };
const owner = {
  user_id: ownerId, participant_id: ownerId.replaceAll("-", ""),
  email: "organizer@example.com", role: "owner", is_self: true, ready: true,
  preferences: p, effective_diet: "veg", effective_allergens: ["peanut"], effective_budget: 500,
};
const guest = {
  ...owner, user_id: guestId, participant_id: guestId.replaceAll("-", ""),
  email: "guest@example.com", role: "member", is_self: false,
  effective_diet: "jain", effective_allergens: ["dairy"], effective_budget: 250,
};
function ownerRoom() {
  return {
    id: groupId, owner_id: ownerId, title: settings.title, role: "owner", status: "OPEN", version: 3,
    created_at: "2026-12-21T12:00:00Z", settings,
    delivery_city: "Bengaluru", delivery_address: "Organizer test address", owner_budget: 500,
    invite_expires_at: "2026-12-22T12:00:00Z", members: [owner, guest], staged_result: null,
  };
}

test("invitation URL contains capability only in fragment", () => {
  const url = new URL(invitationUrl(origin, opaque));
  assert.equal(url.origin, origin);
  assert.equal(url.pathname, "/");
  assert.equal(url.search, "");
  assert.equal(inviteFromFragment(url.hash), opaque);
  assert.equal(parseInviteInput(url.href, origin), opaque);
  assert.equal(parseInviteInput(opaque, origin), opaque);
});

test("rejects malformed, foreign and query-string invitation links", () => {
  assert.equal(inviteFromFragment("#group-invite=short"), null);
  assert.equal(parseInviteInput(invitationUrl("https://foreign.example", opaque), origin), null);
  assert.equal(parseInviteInput(origin + "/?group-invite=" + opaque, origin), null);
  assert.equal(parseInviteInput(origin + "/other#group-invite=" + opaque, origin), null);
  assert.equal(parseInviteInput("javascript:alert(1)", origin), null);
  assert.throws(() => invitationUrl(origin, "bad"));
});

test("organizer room has normalized participant IDs and email bill labels", () => {
  const room = roomViewSchema.parse(ownerRoom());
  assert.equal(allMembersReady(room), true);
  assert.equal(roomBillLabels(room)[guest.participant_id], guest.email);
  assert.equal(roomBillLabels(room)[owner.participant_id], owner.email);
  assert.equal(roomViewSchema.safeParse({ ...ownerRoom(), members: [owner, owner] }).success, false);
  assert.equal(roomViewSchema.safeParse({ ...ownerRoom(), members: [owner, { ...guest, participant_id: owner.participant_id }] }).success, false);
});

test("participant view accepts only permitted private fields", () => {
  const other = { ...owner, is_self: false, email: null, preferences: null,
    effective_diet: null, effective_allergens: null, effective_budget: null };
  const memberRoom = { ...ownerRoom(), role: "member", delivery_address: null, owner_budget: null,
    invite_expires_at: null, members: [other, { ...guest, is_self: true }] };
  assert.equal(roomViewSchema.safeParse(memberRoom).success, true);
  assert.equal(roomViewSchema.safeParse({ ...memberRoom, delivery_address: "Private" }).success, false);
  assert.equal(roomViewSchema.safeParse({ ...memberRoom, members: [{ ...other, email: owner.email }, { ...guest, is_self: true }] }).success, false);
});

test("member input rejects forged identity, excessive quantity and contradictory spice", () => {
  const ready = { ...p, ready: true };
  assert.equal(memberUpdateSchema.safeParse(ready).success, true);
  assert.equal(memberUpdateSchema.safeParse({ ...ready, user_id: ownerId }).success, false);
  assert.equal(memberUpdateSchema.safeParse({ ...ready, quantity: 101 }).success, false);
  assert.equal(memberUpdateSchema.safeParse({ ...ready, quantity: 1.5 }).success, false);
  assert.equal(memberUpdateSchema.safeParse({ ...ready, spice_min: 4, spice_max: 2 }).success, false);
  assert.equal(roomSettingsSchema.safeParse({ ...settings, budget: 0 }).success, false);
  assert.equal(roomSettingsSchema.safeParse({ ...settings, delivery_address: "Other address" }).success, false);
});

test("a group plan is current only for the ready room revision and exact empty cart", () => {
  const room = roomViewSchema.parse(ownerRoom());
  const cart: Cart = {
    cart_id: null, version: 0, restaurant: null, items: [], total_paise: 0, total_rupees: 0,
    eta_minutes: null, budget_paise: 50000, checkout_eligible: false,
    requires_additional_approval: false, issues: [],
  };
  const restaurant = { id: "R001", name: "Test", city: "Bengaluru", cuisine: "Indian", rating: 4,
    open_hours: "10:00-23:00", is_open: true, price_band: 1 };
  const dish = { id: "D0001", restaurant_id: "R001", name: "Dosa", veg_type: "veg",
    jain_friendly: true, spice_level: 2, allergens: [], price_paise: 10000, price_rupees: 100,
    quantity: 1, line_total_paise: 10000, prep_minutes: 10, eta_minutes: 20, rating: 4 };
  const plan = groupPlanSchema.parse({
    status: "READY", message: "Ready", participant_count: 2, split_mode: "equal",
    effective_budget_paise: 50000, requested_budget_paise: 50000, minimum_required_paise: null,
    cart_version: 0, requires_additional_approval: false, restaurant,
    allocations: [owner, guest].map((person) => ({ participant_id: person.participant_id, dish, share_paise: 10000 })),
    total_paise: 20000, eta_minutes: 20,
    constraints_to_carry: { diet: "jain", allergens: ["dairy", "peanut"], budget: 500, max_eta_minutes: 60 },
    group_plan_token: opaque, expires_in_seconds: 300,
  });
  assert.equal(collaborativePlanIsCurrent(room, plan, 3, cart), true);
  assert.equal(collaborativePlanIsCurrent({ ...room, version: 4 }, plan, 3, cart), false);
  assert.equal(collaborativePlanIsCurrent({ ...room, status: "STAGED" }, plan, 3, cart), false);
  assert.equal(collaborativePlanIsCurrent({ ...room, members: room.members.map((m) => ({ ...m, ready: false })) }, plan, 3, cart), false);
  assert.equal(collaborativePlanIsCurrent(room, plan, 3, { ...cart, version: 1 }), false);
  assert.equal(collaborativePlanIsCurrent(room, plan, 3, null), false);
});


test("sidebar lists only started authenticated shared rooms, not lobbies, closed rooms or legacy rooms", () => {
  const base = roomViewSchema.parse(ownerRoom());
  const lobby = { ...base, workflow: "chat" as const, chat_phase: "LOBBY" as const, expected_members: 3 };
  const live = { ...lobby, id: "550e8400-e29b-41d4-a716-446655440003", chat_phase: "CHAT" as const };
  const staged = { ...live, id: "550e8400-e29b-41d4-a716-446655440004", status: "STAGED" as const };
  const closed = { ...live, id: "550e8400-e29b-41d4-a716-446655440005", status: "CLOSED" as const };
  assert.equal(isSharedChatRoom(base), false);
  assert.equal(isSharedChatRoom(lobby), false);
  assert.equal(isSharedChatRoom(live), true);
  assert.deepEqual(sharedChatRooms([base, lobby, live, staged, closed]).map(room => room.id), [live.id, staged.id]);
  assert.equal(isSharedChatRoom({ ...live, role: "member" }), true);
});
