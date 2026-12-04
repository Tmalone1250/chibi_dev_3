import { NextRequest } from "next/server";
import { proxyBackendJson } from "@/lib/backend-proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function DELETE(
  _request: NextRequest,
  context: { params: Promise<{ mint: string }> },
) {
  const { mint } = await context.params;
  return proxyBackendJson(`/api/v1/watchlist/${encodeURIComponent(mint)}`, {
    method: "DELETE",
  });
}
