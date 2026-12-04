/**
 * Server-only operator session helper for browser-to-Next.js authentication.
 *
 * Separates service-to-service BACKEND_API_KEY from browser user authorization:
 * - Browser user submits operator passphrase once to POST /api/auth/session.
 * - Server verifies against TERMINAL_OPERATOR_TOKEN using timingSafeEqual and sets
 *   an HttpOnly, SameSite=Strict HMAC-derived session cookie.
 * - Trading/protection proxy routes verify this cookie before forwarding X-Terminal-User-Token.
 */

import crypto from "node:crypto";
import { cookies } from "next/headers";

export const OPERATOR_COOKIE_NAME = "chibi_operator_session";

function getConfiguredOperatorToken(): string {
  return (process.env.TERMINAL_OPERATOR_TOKEN || "").trim();
}

export function isOperatorAuthConfigured(): boolean {
  return getConfiguredOperatorToken().length > 0;
}

export function deriveSessionCookieValue(token: string): string {
  return crypto
    .createHmac("sha256", token)
    .update("chibi-terminal-operator-session-v1")
    .digest("hex");
}

export function verifyOperatorPassphrase(candidate: string): boolean {
  const expected = getConfiguredOperatorToken();
  if (!expected || !candidate) return false;
  const a = Buffer.from(candidate.trim(), "utf8");
  const b = Buffer.from(expected, "utf8");
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

export async function isOperatorSessionAuthenticated(): Promise<boolean> {
  const expected = getConfiguredOperatorToken();
  if (!expected) return false;
  const store = await cookies();
  const cookieVal = store.get(OPERATOR_COOKIE_NAME)?.value || "";
  if (!cookieVal) return false;
  const expectedCookie = deriveSessionCookieValue(expected);
  const a = Buffer.from(cookieVal, "utf8");
  const b = Buffer.from(expectedCookie, "utf8");
  if (a.length !== b.length) return false;
  return crypto.timingSafeEqual(a, b);
}

export function getOperatorForwardHeader(): Record<string, string> {
  const token = getConfiguredOperatorToken();
  return token ? { "X-Terminal-User-Token": token } : {};
}
