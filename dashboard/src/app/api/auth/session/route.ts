import { NextRequest, NextResponse } from "next/server";
import {
  OPERATOR_COOKIE_NAME,
  deriveSessionCookieValue,
  isOperatorAuthConfigured,
  isOperatorSessionAuthenticated,
  verifyOperatorPassphrase,
} from "@/lib/operator-auth";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  return NextResponse.json(
    {
      configured: isOperatorAuthConfigured(),
      authenticated: await isOperatorSessionAuthenticated(),
    },
    { headers: { "Cache-Control": "no-store, max-age=0" } },
  );
}

function isHttpsRequest(request: NextRequest): boolean {
  const proto = request.headers.get("x-forwarded-proto") || request.nextUrl.protocol.replace(":", "");
  return proto.toLowerCase() === "https";
}

export async function POST(request: NextRequest) {
  if (!isOperatorAuthConfigured()) {
    return NextResponse.json(
      { detail: "TERMINAL_OPERATOR_TOKEN is not configured on the frontend server." },
      { status: 503 },
    );
  }
  let token = "";
  try {
    const body = (await request.json()) as { token?: string };
    token = String(body?.token || "").trim();
  } catch {
    return NextResponse.json({ detail: "Invalid JSON body." }, { status: 400 });
  }

  if (!verifyOperatorPassphrase(token)) {
    return NextResponse.json({ detail: "Invalid operator token." }, { status: 401 });
  }

  const res = NextResponse.json({ authenticated: true });
  res.cookies.set(OPERATOR_COOKIE_NAME, deriveSessionCookieValue(token), {
    httpOnly: true,
    sameSite: "strict",
    secure: isHttpsRequest(request),
    path: "/",
    maxAge: 60 * 60 * 12,
  });
  return res;
}

export async function DELETE(request: NextRequest) {
  const res = NextResponse.json({ authenticated: false });
  res.cookies.set(OPERATOR_COOKIE_NAME, "", {
    httpOnly: true,
    sameSite: "strict",
    secure: isHttpsRequest(request),
    path: "/",
    maxAge: 0,
  });
  return res;
}
