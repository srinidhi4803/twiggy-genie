import { NextRequest } from "next/server";

import {
  establishSession,
  gatewayErrorResponse,
} from "@/lib/server/backend";




export async function POST(request: NextRequest) {
  try {
    return await establishSession(request, "signup");
  } catch (error) {
    return gatewayErrorResponse(error);
  }
}
