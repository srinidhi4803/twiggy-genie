import { z } from "zod";

import { apiRequest, dietSchema } from "./api";
import type { Cart } from "./genie-contracts";
import { groupApplySchema, groupPlanSchema, mealTypeSchema, splitModeSchema, type GroupPlan } from "./group-order";

const uuid = z.string().uuid();
const version = z.number().int().positive();
const budget = z.number().int().positive().max(21_474_836);
const spice = z.number().int().min(0).max(5);
const token = z.string().regex(/^[A-Za-z0-9_-]{43}$/);
const date = z.string().refine((value) => Number.isFinite(Date.parse(value)), "Invalid timestamp");
const role = z.enum(["owner", "member"]);
const status = z.enum(["OPEN", "STAGED", "CLOSED"]);

export const roomSettingsSchema = z.object({
  title: z.string().trim().min(1).max(80),
  budget: budget.nullable(),
  max_eta_minutes: z.number().int().min(1).max(240).nullable(),
  split_mode: splitModeSchema,
}).strict();

const preferenceFields = z.object({
  dish_query: z.string().trim().min(1).max(120).nullable(),
  meal_type: mealTypeSchema.nullable(),
  diet: dietSchema.nullable(),
  allergens: z.array(z.string()).max(32),
  quantity: z.number().int().min(1).max(100),
  budget: budget.nullable(),
  spice_min: spice.nullable(),
  spice_max: spice.nullable(),
});

function validSpice(p: z.infer<typeof preferenceFields>) {
  return p.spice_min === null || p.spice_max === null || p.spice_min <= p.spice_max;
}

export const memberPreferencesSchema = preferenceFields.refine(
  validSpice, "Minimum spice cannot exceed maximum spice.",
);
export const memberUpdateSchema = preferenceFields.extend({ ready: z.boolean() }).strict().refine(
  validSpice, "Minimum spice cannot exceed maximum spice.",
);

const roomSummarySchema = z.object({
  id: uuid,
  title: z.string(),
  status,
  role,
  version,
  created_at: date,
  workflow: z.enum(["preferences", "chat"]).default("preferences"),
  chat_phase: z.enum(["LOBBY", "CHAT"]).nullable().default(null),
  expected_members: z.number().int().min(2).max(20).nullable().default(null),
});

const memberViewSchema = z.object({
  user_id: uuid,
  participant_id: z.string().regex(/^[a-f0-9]{32}$/),
  email: z.string().nullable(),
  role,
  is_self: z.boolean(),
  ready: z.boolean(),
  preferences: memberPreferencesSchema.nullable(),
  effective_diet: dietSchema.nullable(),
  effective_allergens: z.array(z.string()).nullable(),
  effective_budget: budget.nullable(),
});

export const roomViewSchema = roomSummarySchema.extend({
  owner_id: uuid,
  settings: roomSettingsSchema,
  delivery_city: z.string(),
  delivery_address: z.string().nullable(),
  owner_budget: budget.nullable(),
  invite_expires_at: date.nullable(),
  members: z.array(memberViewSchema).min(1).max(20),
  staged_result: groupApplySchema.nullable(),
  chat_started_at: date.nullable().default(null),
}).superRefine((room, context) => {
  const owners = room.members.filter((member) => member.role === "owner");
  const selves = room.members.filter((member) => member.is_self);
  const badIdentity = room.members.some((member) =>
    member.participant_id !== member.user_id.replaceAll("-", "").toLowerCase());
  if (owners.length !== 1 || owners[0]?.user_id !== room.owner_id ||
      selves.length !== 1 || selves[0]?.role !== room.role ||
      !selves[0]?.email || !selves[0]?.preferences ||
      badIdentity || new Set(room.members.map((member) => member.user_id)).size !== room.members.length ||
      room.title !== room.settings.title) {
    context.addIssue({ code: "custom", message: "Inconsistent room membership." });
  }
  if (room.role === "member" && (
    room.delivery_address !== null || room.owner_budget !== null ||
    room.invite_expires_at !== null || room.staged_result !== null ||
    room.members.some((member) => !member.is_self && (
      member.email !== null || member.preferences !== null ||
      member.effective_diet !== null || member.effective_allergens !== null ||
      member.effective_budget !== null
    ))
  )) {
    context.addIssue({ code: "custom", message: "Unexpected private group data." });
  }
});

export const inviteGrantSchema = z.object({
  group_id: uuid,
  invite_token: token,
  expires_at: date,
});

const createResponseSchema = z.object({
  group: roomViewSchema,
  invite: inviteGrantSchema,
}).refine((value) => value.group.id === value.invite.group_id &&
  value.group.role === "owner", "Invitation must belong to the created room.");

export type RoomSettings = z.infer<typeof roomSettingsSchema>;
export type MemberPreferences = z.infer<typeof memberPreferencesSchema>;
export type MemberUpdate = z.infer<typeof memberUpdateSchema>;
export type RoomSummary = z.infer<typeof roomSummarySchema>;
export type RoomView = z.infer<typeof roomViewSchema>;
export type RoomMember = z.infer<typeof memberViewSchema>;
export type InviteGrant = z.infer<typeof inviteGrantSchema>;

const root = "/api/commerce/groups";
const roomPath = (id: string) => `${root}/${uuid.parse(id)}`;

export type ChatRoomSettings = RoomSettings & { budget: number; personal_budget: number; expected_members: number };

export const collaborativeApi = {
  createChat(settings: ChatRoomSettings) {
    return apiRequest(root + "/chat", createResponseSchema, { method: "POST", body: settings });
  },
  chatSettings(id: string, settings: ChatRoomSettings) {
    return apiRequest(roomPath(id) + "/lobby/settings", roomViewSchema, { method: "PUT", body: settings });
  },
  lobby(id: string, budget: number, ready: boolean) {
    return apiRequest(roomPath(id) + "/lobby/me", roomViewSchema, { method: "PUT", body: { budget, ready } });
  },
  start(id: string) {
    return apiRequest(roomPath(id) + "/start", roomViewSchema, { method: "POST" });
  },
  reopen(id: string) {
    return apiRequest(roomPath(id) + "/reopen", roomViewSchema, { method: "POST" });
  },
  list(signal?: AbortSignal) {
    return apiRequest(root, z.array(roomSummarySchema), { signal });
  },
  create(settings: RoomSettings) {
    return apiRequest(root, createResponseSchema, { method: "POST", body: roomSettingsSchema.parse(settings) });
  },
  join(invite: string) {
    return apiRequest(root + "/join", roomViewSchema, {
      method: "POST", body: { invite_token: token.parse(invite) },
    });
  },
  get(id: string, signal?: AbortSignal) {
    return apiRequest(roomPath(id), roomViewSchema, { signal });
  },
  settings(id: string, settings: RoomSettings) {
    return apiRequest(roomPath(id) + "/settings", roomViewSchema, {
      method: "PUT", body: roomSettingsSchema.parse(settings),
    });
  },
  preferences(id: string, preferences: MemberUpdate) {
    return apiRequest(roomPath(id) + "/me", roomViewSchema, {
      method: "PUT", body: memberUpdateSchema.parse(preferences),
    });
  },
  leave(id: string) {
    return apiRequest(roomPath(id) + "/me", z.null(), { method: "DELETE" });
  },
  remove(id: string, participant: string) {
    return apiRequest(roomPath(id) + "/members/" + uuid.parse(participant), roomViewSchema, { method: "DELETE" });
  },
  invite(id: string) {
    return apiRequest(roomPath(id) + "/invite", inviteGrantSchema, { method: "POST" });
  },
  revoke(id: string) {
    return apiRequest(roomPath(id) + "/invite", roomViewSchema, { method: "DELETE" });
  },
  plan(id: string) {
    return apiRequest(roomPath(id) + "/plan", groupPlanSchema, { method: "POST" });
  },
  apply(id: string, planToken: string) {
    return apiRequest(roomPath(id) + "/apply", groupApplySchema, {
      method: "POST", body: { group_plan_token: token.parse(planToken) },
    });
  },
  close(id: string) {
    return apiRequest(roomPath(id) + "/close", roomViewSchema, { method: "POST" });
  },
};

const fragmentPrefix = "#group-invite=";

export function inviteFromFragment(fragment: string): string | null {
  if (!fragment.startsWith(fragmentPrefix)) return null;
  const parsed = token.safeParse(fragment.slice(fragmentPrefix.length));
  return parsed.success ? parsed.data : null;
}

export function invitationUrl(origin: string, invitation: string) {
  const url = new URL("/", origin);
  if (!["https:", "http:"].includes(url.protocol)) throw new Error("Invalid application origin.");
  url.hash = fragmentPrefix + token.parse(invitation);
  return url.href;
}

// Pasted links must point to this instance. We extract only the opaque token;
// the supplied URL is never fetched or used as an API destination.
export function parseInviteInput(value: string, origin: string): string | null {
  const raw = token.safeParse(value.trim());
  if (raw.success) return raw.data;
  try {
    const url = new URL(value.trim());
    if (url.origin !== origin || url.pathname !== "/" || url.search || url.username || url.password) return null;
    return inviteFromFragment(url.hash);
  } catch {
    return null;
  }
}

export function readInviteFragment() {
  return typeof window === "undefined" ? null : inviteFromFragment(window.location.hash);
}

export function subscribeInviteFragment(callback: () => void) {
  window.addEventListener("hashchange", callback);
  window.addEventListener("popstate", callback);
  return () => {
    window.removeEventListener("hashchange", callback);
    window.removeEventListener("popstate", callback);
  };
}

export function clearInviteFragment() {
  if (readInviteFragment() !== null) {
    window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    window.dispatchEvent(new Event("hashchange"));
  }
}

export function memberLabel(member: RoomMember, index: number) {
  return member.email ?? (member.role === "owner" ? "Organizer" : `Member ${index + 1}`);
}

export function roomBillLabels(room: RoomView) {
  return Object.fromEntries(room.members.map((member, index) =>
    [member.participant_id, memberLabel(member, index)]));
}

/** Chat rooms remain distinct from personal Genie conversations and retain
 * their authenticated room ID. Lobby-only and closed rooms never appear here. */
export function isSharedChatRoom(room: RoomSummary) {
  return room.workflow === "chat" && room.chat_phase === "CHAT" && room.status !== "CLOSED";
}

export function sharedChatRooms(rooms: RoomSummary[]) {
  return rooms.filter(isSharedChatRoom);
}

export function allMembersReady(room: RoomView) {
  return room.members.length >= 2 && room.members.every((member) => member.ready);
}

export function collaborativePlanIsCurrent(room: RoomView, plan: GroupPlan, versionAtPlan: number, cart: Cart | null) {
  return room.role === "owner" && room.status === "OPEN" && room.version === versionAtPlan &&
    allMembersReady(room) && cart !== null && cart.items.length === 0 &&
    cart.version === plan.cart_version && plan.participant_count === room.members.length &&
    (plan.status !== "READY" || (
      new Set(plan.allocations.map((row) => row.participant_id)).size === room.members.length &&
      plan.allocations.every((row) => room.members.some((member) => member.participant_id === row.participant_id))
    ));
}
