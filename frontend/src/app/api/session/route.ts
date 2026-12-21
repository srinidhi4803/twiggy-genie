import { connection, NextRequest } from "next/server";

import {
  assertSameOrigin,
  backendRequest,
  clearSession,
  establishSession,
  forwardResponse,
  gatewayErrorResponse,
  jsonResponse,
  requireSession,
  sessionToken,
} from "@/lib/server/backend";




export async function GET(request: NextRequest) {
  await connection();

  try {
    const upstream = await backendRequest("/api/auth/me", {
      token: requireSession(request),
      signal: request.signal,
    });

    const response = forwardResponse(upstream);

    return upstream.status === 401
      ? clearSession(response)
      : response;
  } catch (error) {
    return gatewayErrorResponse(error);
  }
}

export async function POST(request: NextRequest) {
  try {
    return await establishSession(request, "login");
  } catch (error) {
    return gatewayErrorResponse(error);
  }
}

export async function DELETE(request: NextRequest) {
  try {
    assertSameOrigin(request);

    const token = sessionToken(request);

    if (!token) {
      return clearSession(
        jsonResponse({ authenticated: false }),
      );
    }

    try {
      const upstream = await backendRequest("/api/auth/logout", {
        token,
        method: "POST",
      });

      if (upstream.ok || upstream.status === 401) {
        return clearSession(
          jsonResponse({ authenticated: false }),
        );
      }

      return clearSession(
        jsonResponse(
          {
            detail: {
              code: "REVOCATION_UNVERIFIED",
              message:
                "Local session cleared. Server revocation could not be verified.",
            },
          },
          502,
        ),
      );
    } catch {
      return clearSession(
        jsonResponse(
          {
            detail: {
              code: "REVOCATION_UNVERIFIED",
              message:
                "Local session cleared. Server revocation could not be verified.",
            },
          },
          502,
        ),
      );
    }
  } catch (error) {
    return gatewayErrorResponse(error);
  }
}
