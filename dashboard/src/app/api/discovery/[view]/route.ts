import { NextRequest } from "next/server";
import { proxyBackendJson } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const ALLOWED_GET_VIEWS = new Set(["recommended", "trending", "new", "status"]);

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ view: string }> },
) {
  const { view } = await context.params;
  if (!ALLOWED_GET_VIEWS.has(view)) {
    return Response.json({ detail: "Unknown discovery view" }, { status: 404 });
  }
  return proxyBackendJson(`/api/v1/discovery/${view}`, {
    search: request.nextUrl.search,
  });
}

export async function POST(
  _request: NextRequest,
  context: { params: Promise<{ view: string }> },
) {
  const { view } = await context.params;
  if (view !== "refresh") {
    return Response.json({ detail: "Unsupported discovery action" }, { status: 405 });
  }
  return proxyBackendJson("/api/v1/discovery/refresh", { method: "POST" });
}
