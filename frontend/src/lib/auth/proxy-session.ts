/**
 * The session check the proxy runs on every request.
 *
 * Nothing runs between creating the client and the session check: the
 * library's own guide warns that code between the two causes sessions to
 * be dropped at random. The check is `getClaims()`, which the
 * documentation names for protecting pages: it verifies the access token
 * locally against the project's signing keys (through the shared JWKS
 * cache, so a valid unexpired session costs the provider nothing) and,
 * reading through `getSession`, refreshes a token that has expired,
 * writing the rotated cookies back through the adapter onto the response
 * the proxy will return.
 *
 * When the project signs with a symmetric legacy key, `getClaims` cannot
 * verify locally and falls back to `getUser` — one Auth-server round trip
 * per request. New projects sign asymmetrically; see
 * the library's own process-wide key-set cache.
 */

import { createSupabaseClient, type SupabaseCookieAdapter } from "@/lib/supabase/client";

/**
 * Refresh and verify the session for this request, through the adapter's
 * cookie store.
 *
 * @param adapter - The request's cookie adapter: reads the request, writes
 *   the response.
 * @param options - `fetch` replaces the transport (tests).
 * @returns Nothing: the effect is the adapter's writes. A request with no
 *   session stays without one; that is the shells' decision to make.
 */
export async function refreshSession(
  adapter: SupabaseCookieAdapter,
  options: { fetch?: typeof globalThis.fetch } = {},
): Promise<void> {
  const supabase = createSupabaseClient(adapter, options);
  await supabase.auth.getClaims();
}
