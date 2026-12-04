import { NextRequest } from "next/server";
import { proxyBackendJson } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  return proxyBackendJson("/api/v1/recommendations/analytics", {
    search: request.nextUrl.search,
  });
}
