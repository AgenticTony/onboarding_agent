/**
 * `/auth/callback`: where the magic link lands.
 *
 * The core exchanges the code and validates `next`; this handler resolves
 * the redirect against this request's own origin and refuses anything
 * that leaves it (the second wall behind the path validator), then
 * applies the library's cache-prevention headers.
 */

import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import { handleAuthCallback, resolveCallbackRedirect } from "@/lib/auth/callback";
import { routeCookieAdapter, applyPendingHeaders } from "@/lib/supabase/next-adapters";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<NextResponse> {
  const url = new URL(request.url);
  const cookieStore = await cookies();
  const { adapter, pendingHeaders } = routeCookieAdapter(cookieStore);
  const result = await handleAuthCallback(adapter, {
    code: url.searchParams.get("code"),
    next: url.searchParams.get("next"),
    flow: url.searchParams.get("flow"),
  });
  const response = NextResponse.redirect(resolveCallbackRedirect(result.redirectTo, url.origin), { status: 303 });
  applyPendingHeaders(response, pendingHeaders);
  return response;
}
