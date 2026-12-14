/**
 * Sign-out: revoke at the provider, then make sure no cookie survives.
 *
 * The library's `signOut` (global scope) revokes the refresh token on the
 * provider and clears the local session only once the provider accepts —
 * a device offline keeps the session. This application's sign-out clears
 * the cookies regardless: the browser must never keep a session the user
 * asked to end, and the provider revoke still happened when it could.
 */

import type { SupabaseCookieAdapter } from "@/lib/supabase/client";
import { createSupabaseClient, SUPABASE_COOKIE_OPTIONS } from "@/lib/supabase/client";

/** The library's cookie namespace: the storage key and its chunked forms. */
const AUTH_COOKIE = /^sb-.+-auth-token(\.\d+)?$/;
const VERIFIER_COOKIE = /-code-verifier$/;

/**
 * End the session everywhere it lives.
 *
 * @param adapter - The request's cookie adapter.
 * @param options - `fetch` replaces the transport (tests).
 * @returns Nothing: the effect is the provider call and the adapter's
 *   writes. A failed revoke is not an error the user can fix; the cookies
 *   are cleared either way.
 */
export async function signOut(
  adapter: SupabaseCookieAdapter,
  options: { fetch?: typeof globalThis.fetch } = {},
): Promise<void> {
  const before = adapter
    .getAll()
    .map((cookie) => cookie.name)
    .filter((name) => AUTH_COOKIE.test(name) || VERIFIER_COOKIE.test(name));
  // The cookie is cleared whatever the provider answers — including a
  // settings error at client creation. The clear happens after signOut
  // has read the session (the library reads cookies during the call), so
  // the revoke still carries the old token.
  const clears = before.map((name) => ({ name, value: "", options: { ...SUPABASE_COOKIE_OPTIONS, maxAge: 0 } }));
  let supabase;
  try {
    supabase = createSupabaseClient(adapter, options);
  } catch (error) {
    adapter.setAll(clears);
    throw error;
  }
  try {
    await supabase.auth.signOut();
  } finally {
    adapter.setAll(clears);
  }
}
