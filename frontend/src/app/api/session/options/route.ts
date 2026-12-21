import { connection } from "next/server";

import {
  backendRequest,
  forwardResponse,
  gatewayErrorResponse,
} from "@/lib/server/backend";

export async function GET() {
  await connection();

  try {
    const upstream = await backendRequest("/api/catalogue/options");
    return forwardResponse(upstream);
  } catch (error) {
    return gatewayErrorResponse(error);
  }
}
