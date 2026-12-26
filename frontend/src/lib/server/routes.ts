import "server-only";

import { GatewayError } from "./backend";

const UUID =
  "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";

const RESTAURANT = "[A-Za-z0-9_-]{1,16}";
const group = `groups/${UUID}`;
const conversation = `genie/conversations/${UUID}`;
const turn = `${conversation}/turns/${UUID}`;

interface Rule {
  method: string;
  pattern: RegExp;
  streaming?: boolean;
}

const rules: Rule[] = [
  { method: "GET", pattern: /^genie\/workspace$/ },
  { method: "PUT", pattern: /^auth\/profile$/ },

  { method: "GET", pattern: /^cart$/ },
  { method: "POST", pattern: /^cart\/items$/ },
  { method: "PATCH", pattern: /^cart$/ },
  { method: "POST", pattern: /^cart\/change\/recommendation$/ },
  { method: "POST", pattern: /^cart\/change$/ },
  { method: "POST", pattern: /^cart\/change\/approve$/ },
  { method: "POST", pattern: /^cart\/group\/plan$/ },
  { method: "POST", pattern: /^cart\/group\/apply$/ },

  { method: "GET", pattern: /^groups$/ },
  { method: "POST", pattern: /^groups$/ },
  { method: "POST", pattern: /^groups\/join$/ },
  { method: "POST", pattern: /^groups\/chat$/ },
  { method: "PUT", pattern: new RegExp(`^${group}/lobby/settings$`) },
  { method: "PUT", pattern: new RegExp(`^${group}/lobby/me$`) },
  { method: "POST", pattern: new RegExp(`^${group}/start$`) },
  { method: "POST", pattern: new RegExp(`^${group}/reopen$`) },
  { method: "GET", pattern: new RegExp(`^${group}/chat$`) },
  { method: "POST", pattern: new RegExp(`^${group}/chat/messages$`) },
  { method: "PUT", pattern: new RegExp(`^${group}/chat/choices$`) },
  { method: "PUT", pattern: new RegExp(`^${group}/chat/ready$`) },
  { method: "POST", pattern: new RegExp(`^${group}/chat/stage$`) },
  { method: "GET", pattern: new RegExp(`^${group}$`) },
  { method: "PUT", pattern: new RegExp(`^${group}/settings$`) },
  { method: "PUT", pattern: new RegExp(`^${group}/me$`) },
  { method: "DELETE", pattern: new RegExp(`^${group}/me$`) },
  { method: "DELETE", pattern: new RegExp(`^${group}/members/${UUID}$`) },
  { method: "POST", pattern: new RegExp(`^${group}/invite$`) },
  { method: "DELETE", pattern: new RegExp(`^${group}/invite$`) },
  { method: "POST", pattern: new RegExp(`^${group}/plan$`) },
  { method: "POST", pattern: new RegExp(`^${group}/apply$`) },
  { method: "POST", pattern: new RegExp(`^${group}/close$`) },

  { method: "POST", pattern: /^catalogue\/search$/ },

  {
    method: "GET",
    pattern: new RegExp(
      `^catalogue/restaurants/${RESTAURANT}/menu$`,
    ),
  },
  {
    method: "POST",
    pattern: new RegExp(
      `^catalogue/restaurants/${RESTAURANT}/menu/search$`,
    ),
  },

  {
    method: "GET",
    pattern: new RegExp(`^orders/${UUID}$`),
  },
  {
    method: "POST",
    pattern: new RegExp(`^orders/${UUID}/cancel$`),
  },

  { method: "GET", pattern: /^genie\/conversations$/ },
  { method: "POST", pattern: /^genie\/conversations$/ },

  {
    method: "GET",
    pattern: new RegExp(`^${conversation}$`),
  },
  {
    method: "POST",
    pattern: new RegExp(`^${conversation}/turns$`),
  },
  {
    method: "GET",
    pattern: new RegExp(`^${turn}$`),
  },
  {
    method: "GET",
    pattern: new RegExp(`^${turn}/events$`),
    streaming: true,
  },
  {
    method: "POST",
    pattern: new RegExp(`^${turn}/recover$`),
  },
];

export function resolveRoute(
  method: string,
  segments: string[],
) {
  const path = segments.join("/");

  const rule = rules.find(
    (candidate) =>
      candidate.method === method &&
      candidate.pattern.test(path),
  );

  if (!rule) {
    throw new GatewayError(
      "ENDPOINT_NOT_ALLOWED",
      "Endpoint not found.",
      404,
    );
  }

  return {
    path: `/api/${path}`,
    streaming: rule.streaming === true,
  };
}

export function validateCursor(value: string): string {
  if (
    !/^\d{1,16}$/.test(value) ||
    !Number.isSafeInteger(Number(value))
  ) {
    throw new GatewayError(
      "INVALID_EVENT_CURSOR",
      "Invalid event cursor.",
      400,
    );
  }

  return String(Number(value));
}
