/**
 * The proxy: runs before every route, refreshing the session.
 *
 * This is the library's own documented Next.js pattern, followed exactly:
 * the client is created for this request, the session check (`getClaims`)
 * runs immediately — nothing between the two, or users get signed out at
 * random — and every cookie the refresh writes lands on the request (so
 * handlers downstream see the refreshed session) and on the response this
 * proxy returns, together with the cache-prevention headers the library
 * hands over. The response object the library wrote to is the one
 * returned, never a fresh one built beside it: that is how cookies get
 * lost.
 *
 * Next.js 16: the file is `proxy.ts` (it was `middleware.ts` before 16),
 * it always runs on Node.js, and it may not declare a route segment
 * config. The matcher below is a static literal in this file — Next
 * requires that — covering everything except static assets, so pages and
 * the `/api` bridge both see the refresh; `tests/wo08_session.test.ts`
 * reads it from here and pins it.
 */

import { NextResponse, type NextRequest } from "next/server";
import type { ResponseCookie } from "next/dist/compiled/@edge-runtime/cookies";

import { getDictionary } from "@/i18n";
import { errorResponse } from "@/lib/api/errors";
import { refreshSession } from "@/lib/auth/proxy-session";
import { isSessionCookieName } from "@/lib/auth/session";
import { proxyCookieAdapter } from "@/lib/supabase/next-adapters";
import { SupabaseSettingsError } from "@/lib/utils/settings";

/** The API mount: under it, even the proxy answers in the one error shape. */
const API_PREFIX = "/api/";

/**
 * @param request - The inbound request.
 * @param deps - `fetch` replaces the transport (tests). Next itself calls
 *   this function with the request only; the parameter exists so the
 *   proxy's own behaviour is testable without a server.
 */
export async function proxy(
  request: NextRequest,
  deps: { fetch?: typeof globalThis.fetch } = {},
): Promise<Response> {
  let response: NextResponse = NextResponse.next({ request });
  const adapter = proxyCookieAdapter(
    () => request.cookies.getAll().map(({ name, value }) => ({ name, value })),
    (batch, headers) => {
      // The request's cookie view is updated first, so the route handlers
      // and components downstream of this proxy read the refreshed
      // session, not the stale one the browser sent. The response is then
      // rebuilt once for the whole batch and carries every cookie of it —
      // chunks and removals alike; rebuilding per cookie would leave only
      // the last on the wire and silently sign the user out.
      for (const write of batch) {
        request.cookies.set(write.name, write.value);
      }
      response = NextResponse.next({ request });
      for (const write of batch) {
        response.cookies.set(write.name, write.value, write.options as Partial<ResponseCookie>);
      }
      for (const [name, value] of Object.entries(headers ?? {})) {
        if (!response.headers.has(name)) response.headers.set(name, value);
      }
    },
  );
  try {
    await refreshSession(adapter, { fetch: deps.fetch });
  } catch (error) {
    // The matcher covers every route, so anything thrown here is a 500 on
    // every page. A settings error is a deployment fault: answer 503 — the
    // one error shape under the API mount, a plain 503 page elsewhere.
    if (error instanceof SupabaseSettingsError) {
      const copy = getDictionary("en").bridge.misconfigured;
      if (request.nextUrl.pathname.startsWith(API_PREFIX)) {
        return errorResponse(503, "service_unavailable", copy);
      }
      return new NextResponse(copy, {
        status: 503,
        headers: { "cache-control": "no-store" },
      });
    }
    // Anything else the session check throws is an untrusted cookie the
    // reader could not stomach (readSession logs the class). The visitor
    // must not lose every route to one crafted value: clear the session
    // cookie names on the response so the browser recovers, and let the
    // request continue as if there were no session.
    console.error(`proxy session check failed: ${error instanceof Error ? error.constructor.name : "unknown error"}`); // i18n-ok: operator log by error class, never a value from the cookie
    for (const { name } of request.cookies.getAll()) {
      if (isSessionCookieName(name)) {
        request.cookies.set(name, "");
        response.cookies.set(name, "", { path: "/", maxAge: 0 });
      }
    }
  }
  return response;
}

export const config = {
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp)$).*)" // i18n-ok: routing pattern, not copy
  ],
};
