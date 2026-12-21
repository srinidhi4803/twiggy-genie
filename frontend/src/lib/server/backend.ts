import "server-only";

import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";

const SESSION_COOKIE = "twiggy_session";
const MAX_BODY_BYTES = 32_768;

export class GatewayError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly status: number,
  ) {
    super(message);
  }
}

function configuredOrigin(
  name: "APP_ORIGIN" | "BACKEND_URL",
): string {
  const value = process.env[name];

  if (!value) {
    throw new GatewayError(
      "CONFIGURATION_ERROR",
      "Server configuration is unavailable.",
      503,
    );
  }

  const url = new URL(value);

  if (
    !["http:", "https:"].includes(url.protocol) ||
    url.username ||
    url.password ||
    url.pathname !== "/" ||
    url.search ||
    url.hash
  ) {
    throw new GatewayError(
      "CONFIGURATION_ERROR",
      "Invalid server configuration.",
      503,
    );
  }

  return url.origin;
}

export function assertSameOrigin(request: NextRequest) {
  const expected = configuredOrigin("APP_ORIGIN");
  const actual = request.headers.get("origin");

  if (actual !== expected) {
    throw new GatewayError(
      "ORIGIN_NOT_ALLOWED",
      "Request origin is not allowed.",
      403,
    );
  }
}

export function sessionToken(request: NextRequest) {
  return request.cookies.get(SESSION_COOKIE)?.value;
}

export function requireSession(request: NextRequest): string {
  const token = sessionToken(request);

  if (!token) {
    throw new GatewayError(
      "AUTHENTICATION_REQUIRED",
      "Please sign in.",
      401,
    );
  }

  return token;
}

export function jsonResponse(
  data: unknown,
  status = 200,
): NextResponse {
  return NextResponse.json(data, {
    status,
    headers: {
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

export function gatewayErrorResponse(error: unknown) {
  if (error instanceof GatewayError) {
    return jsonResponse(
      {
        detail: {
          code: error.code,
          message: error.message,
        },
      },
      error.status,
    );
  }

  return jsonResponse(
    {
      detail: {
        code: "BACKEND_UNAVAILABLE",
        message: "The service is temporarily unavailable.",
      },
    },
    502,
  );
}

export async function readJsonBody(
  request: NextRequest,
  required = true,
): Promise<string | undefined> {
  if (!request.body) {
    if (required) {
      throw new GatewayError(
        "BODY_REQUIRED",
        "A JSON request body is required.",
        400,
      );
    }

    return undefined;
  }

  const declaredLength = Number(
    request.headers.get("content-length") ?? "0",
  );

  if (declaredLength > MAX_BODY_BYTES) {
    throw new GatewayError(
      "BODY_TOO_LARGE",
      "Request body is too large.",
      413,
    );
  }

  const reader = request.body.getReader();
  const decoder = new TextDecoder();

  let bytes = 0;
  let text = "";

  try {
    while (true) {
      const { done, value } = await reader.read();

      if (done) break;

      bytes += value.byteLength;

      if (bytes > MAX_BODY_BYTES) {
        await reader.cancel();

        throw new GatewayError(
          "BODY_TOO_LARGE",
          "Request body is too large.",
          413,
        );
      }

      text += decoder.decode(value, { stream: true });
    }

    text += decoder.decode();
  } finally {
    reader.releaseLock();
  }

  if (!text.trim() && !required) {
    return undefined;
  }

  const contentType =
    request.headers.get("content-type") ?? "";

  if (!contentType.toLowerCase().startsWith("application/json")) {
    throw new GatewayError(
      "UNSUPPORTED_CONTENT_TYPE",
      "Content type must be application/json.",
      415,
    );
  }

  try {
    const parsed: unknown = JSON.parse(text);

    if (
      parsed === null ||
      typeof parsed !== "object" ||
      Array.isArray(parsed)
    ) {
      throw new Error("Expected JSON object");
    }

    return JSON.stringify(parsed);
  } catch {
    throw new GatewayError(
      "INVALID_JSON",
      "Invalid JSON request body.",
      400,
    );
  }
}

interface BackendOptions {
  method?: string;
  token?: string;
  body?: string;
  signal?: AbortSignal;
  streaming?: boolean;
  lastEventId?: string;
}

export async function backendRequest(
  path: string,
  options: BackendOptions = {},
): Promise<Response> {
  if (!path.startsWith("/api/") || path.includes("\\") ||
      path.startsWith("//")) {
    throw new GatewayError(
      "INVALID_BACKEND_PATH",
      "Invalid backend endpoint.",
      400,
    );
  }

  const origin = configuredOrigin("BACKEND_URL");
  const url = new URL(path, origin);

  if (url.origin !== origin || !url.pathname.startsWith("/api/")) {
    throw new GatewayError(
      "INVALID_BACKEND_PATH",
      "Invalid backend endpoint.",
      400,
    );
  }

  const headers = new Headers({
    Accept: options.streaming
      ? "text/event-stream"
      : "application/json",
  });

  if (options.token) {
    headers.set("Authorization", `Bearer ${options.token}`);
  }

  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }

  if (options.lastEventId) {
    headers.set("Last-Event-ID", options.lastEventId);
  }

  let signal = options.signal;

  if (!options.streaming) {
    const timeout = AbortSignal.timeout(20_000);
    signal = signal
      ? AbortSignal.any([signal, timeout])
      : timeout;
  }

  return fetch(url, {
    method: options.method ?? "GET",
    headers,
    body: options.body,
    signal,
    cache: "no-store",
    redirect: "error",
  });
}

export function forwardResponse(upstream: Response): NextResponse {
  if (upstream.status >= 500) {
    return gatewayErrorResponse(null);
  }

  const headers = new Headers({
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
  });

  const contentType = upstream.headers.get("content-type");

  if (contentType) {
    headers.set("Content-Type", contentType);
  }

  if (contentType?.includes("text/event-stream")) {
    headers.set("X-Accel-Buffering", "no");
    headers.set("Cache-Control", "no-cache, no-store, no-transform");
  } else if (
    upstream.body &&
    !contentType?.includes("application/json")
  ) {
    return gatewayErrorResponse(null);
  }

  return new NextResponse(upstream.body, {
    status: upstream.status,
    headers,
  });
}

function cookieOptions() {
  return {
    httpOnly: true,
    secure: configuredOrigin("APP_ORIGIN").startsWith("https:"),
    sameSite: "lax" as const,
    path: "/",
  };
}

export function clearSession(response: NextResponse) {
  response.cookies.set(SESSION_COOKIE, "", {
    ...cookieOptions(),
    maxAge: 0,
  });

  return response;
}

const tokenSchema = z.object({
  token: z.string().min(32),
  token_type: z.literal("bearer"),
  expires_at: z.string(),
});

export async function establishSession(
  request: NextRequest,
  operation: "login" | "signup",
): Promise<NextResponse> {
  assertSameOrigin(request);

  const body = await readJsonBody(request);

  const upstream = await backendRequest(
    `/api/auth/${operation}`,
    {
      method: "POST",
      body,
      signal: request.signal,
    },
  );

  if (!upstream.ok) {
    return forwardResponse(upstream);
  }

  const parsed = tokenSchema.safeParse(await upstream.json());

  if (!parsed.success) {
    return gatewayErrorResponse(null);
  }

  const expires = new Date(parsed.data.expires_at);

  if (
    !Number.isFinite(expires.getTime()) ||
    expires.getTime() <= Date.now()
  ) {
    return gatewayErrorResponse(null);
  }

  // Never return the API bearer token in the response body.
  const response = jsonResponse(
    { authenticated: true },
    upstream.status,
  );

  response.cookies.set(
    SESSION_COOKIE,
    parsed.data.token,
    {
      ...cookieOptions(),
      expires,
    },
  );

  return response;
}
