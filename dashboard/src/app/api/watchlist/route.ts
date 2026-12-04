import { NextRequest } from "next/server";
import { proxyBackendJson } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  return proxyBackendJson("/api/v1/watchlist");
}

export async function POST(request: NextRequest) {
  const body = await request.text();
  return proxyBackendJson("/api/v1/watchlist", { method: "POST", body });
}
