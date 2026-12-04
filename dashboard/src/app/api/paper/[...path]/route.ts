import { NextRequest } from "next/server";
import { proxyBackendJson } from "@/lib/backend-proxy";
import {
  getOperatorForwardHeader,
  isOperatorAuthConfigured,
  isOperatorSessionAuthenticated,
} from "@/lib/operator-auth";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const ALLOWED_ROOTS = new Set([
  "portfolio",
  "positions",
  "trades",
  "quotes",
  "protections",
  "presets",
  "alerts",
]);

async function handle(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
  method: "GET" | "POST" | "PUT" | "DELETE",
) {
  if (!isOperatorAuthConfigured()) {
    return Response.json(
      { detail: "TERMINAL_OPERATOR_TOKEN is not configured; paper trading proxy is locked." },
      { status: 503 },
    );
  }
  if (!(await isOperatorSessionAuthenticated())) {
    return Response.json(
      { detail: "Unlock your operator session to access paper trading and position protection." },
      { status: 401 },
    );
  }

  const { path } = await context.params;
  if (!path || path.length === 0 || !ALLOWED_ROOTS.has(path[0])) {
    return Response.json({ detail: "Unknown paper trading endpoint." }, { status: 404 });
  }

  const targetPath = `/api/v1/paper/${path.map(encodeURIComponent).join("/")}`;
  const body = method === "POST" || method === "PUT" ? await request.text() : undefined;
  return proxyBackendJson(targetPath, {
    method,
    body,
    search: request.nextUrl.search,
    extraHeaders: getOperatorForwardHeader(),
  });
}

export async function GET(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return handle(req, ctx, "GET");
}
export async function POST(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return handle(req, ctx, "POST");
}
export async function PUT(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return handle(req, ctx, "PUT");
}
export async function DELETE(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return handle(req, ctx, "DELETE");
}
