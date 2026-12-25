import { connection, NextRequest } from "next/server";

import {
  assertSameOrigin,
  backendRequest,
  clearSession,
  forwardResponse,
  GatewayError,
  gatewayErrorResponse,
  readJsonBody,
  requireSession,
} from "@/lib/server/backend";

import {
  resolveRoute,
  validateCursor,
} from "@/lib/server/routes";




type Context = {
  params: Promise<{ path: string[] }>;
};

async function proxy(
  request: NextRequest,
  context: Context,
) {
  await connection();

  try {
    const { path } = await context.params;
    const method = request.method;
    const route = resolveRoute(method, path);

    const token = requireSession(request);

    if (method !== "GET") {
      assertSameOrigin(request);
    }

    let destination = route.path;
    let lastEventId: string | undefined;

    const query = request.nextUrl.searchParams;

    for (const key of query.keys()) {
      if (!route.streaming || key !== "after_sequence") {
        throw new GatewayError(
          "INVALID_QUERY",
          "Unsupported query parameter.",
          400,
        );
      }
    }

    if (route.streaming) {
      const cursors = query.getAll("after_sequence");

      if (cursors.length > 1) {
        throw new GatewayError(
          "INVALID_EVENT_CURSOR",
          "Duplicate event cursor.",
          400,
        );
      }

      if (cursors.length === 1) {
        destination +=
          `?after_sequence=${validateCursor(cursors[0])}`;
      }

      const header = request.headers.get("last-event-id");

      if (header !== null) {
        lastEventId = validateCursor(header);
      }
    }

    const body =
      method === "GET"
        ? undefined
        : await readJsonBody(request, false);

    const upstream = await backendRequest(destination, {
      method,
      token,
      body,
      streaming: route.streaming,
      signal: request.signal,
      lastEventId,
    });

    const response = forwardResponse(upstream);

    return upstream.status === 401
      ? clearSession(response)
      : response;
  } catch (error) {
    return gatewayErrorResponse(error);
  }
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
