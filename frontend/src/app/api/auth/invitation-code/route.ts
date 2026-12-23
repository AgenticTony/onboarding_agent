/**
 * `POST /api/auth/invitation-code`: email the sign-in code for the
 * invitation whose token the page holds.
 *
 * The origin check, validation, address lookup and provider call live in
 * the tested core; this handler adapts Next's objects and stamps the
 * library's cache-prevention headers.
 */

import { cookies } from "next/headers";
import type { NextRequest } from "next/server";

import { handleInvitationCodeRoute } from "@/lib/auth/invitation-sign-in";
import { routeCookieAdapter, applyPendingHeaders } from "@/lib/supabase/next-adapters";

export const dynamic = "force-dynamic";

export async function POST(request: NextRequest): Promise<Response> {
  const cookieStore = await cookies();
  const { adapter, pendingHeaders } = routeCookieAdapter(cookieStore);
  let body: unknown = undefined;
  try {
    body = await request.json();
  } catch {
    body = undefined; // the core's validation refuses an absent body
  }
  const response = await handleInvitationCodeRoute(adapter, {
    origin: request.headers.get("origin"),
    body,
    headers: request.headers,
  });
  applyPendingHeaders(response, pendingHeaders);
  return response;
}
