/**
 * `POST /api/auth/sign-in`: the magic-link request.
 *
 * The origin check, validation and provider call live in the tested core;
 * this handler adapts Next's objects, parses the body and stamps the
 * library's cache-prevention headers.
 */

import { cookies } from "next/headers";
import type { NextRequest } from "next/server";

import { handleSignInRoute } from "@/lib/auth/sign-in-route";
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
  const response = await handleSignInRoute(adapter, {
    origin: request.headers.get("origin"),
    body,
  });
  applyPendingHeaders(response, pendingHeaders);
  return response;
}
