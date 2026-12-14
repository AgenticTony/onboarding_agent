/**
 * The one place a Supabase client is created (server-side, always).
 *
 * No Supabase client runs in the browser: this module is imported only by
 * the proxy, route handlers and server components, and a test fails if a
 * file that declares `"use client"` ever imports it. The client is created
 * per request — never kept in a module-level variable, which the library's
 * own documentation warns about for serverless.
 *
 * The cookie options are set here and nowhere else. The library's own
 * defaults are `httpOnly: false`: without `cookieOptions` the session
 * cookie would be readable by page scripts, and one injected script would
 * be a stolen session. Routing every client through this factory means no
 * route can forget them.
 */

import { createServerClient } from "@supabase/ssr";
import type { SupabaseClient } from "@supabase/supabase-js";

import { supabaseConfig } from "@/lib/utils/settings";

/** One cookie write as the library hands it to `setAll`. */


/**
 * What a caller must provide to store the session: read every cookie of
 * the request, and apply every write the library makes to the response.
 * `getAll` may receive key hints and must ignore them, returning the whole
 * jar.
 */
/** One cookie write as the library hands it to `setAll`. */
export interface SupabaseCookieWrite {
  name: string;
  value: string;
  options?: Record<string, unknown>;
}

export interface SupabaseCookieAdapter {
  /**
   * The value is optional because a page render hands an emptied cookie
   * over as `{ name }` (value undefined); every reader treats
   * missing-or-empty alike.
   */
  getAll(_keyHints?: string[]): Array<{ name: string; value?: string }>;
  setAll(cookies: SupabaseCookieWrite[], headers?: Record<string, string>): void;
}

/**
 * The session cookie options: http-only, Lax, Secure, host-only.
 *
 * `SameSite=Lax`, not `Strict`: the magic link arrives as a top-level
 * navigation from an email client, and the PKCE code verifier cookie must
 * travel with that navigation. A `Strict` cookie does not, and every
 * sign-in would die on the callback with a missing verifier. Nobody should
 * tighten this to `Strict` without moving the flow off email links.
 */
export const SUPABASE_COOKIE_OPTIONS = {
  httpOnly: true,
  sameSite: "lax",
  secure: true,
  path: "/",
} as const;

/**
 * Create the server-side Supabase client for one request.
 *
 * @param adapter - The cookie store for this request.
 * @param options - `fetch` replaces the transport (tests); production uses
 *   the platform's `fetch`.
 * @returns A Supabase client with the session cookie options applied.
 * @throws Error naming the missing setting when the project URL or key is
 *   not configured.
 */
export function createSupabaseClient(
  adapter: SupabaseCookieAdapter,
  options: { fetch?: typeof globalThis.fetch } = {},
): SupabaseClient {
  const config = supabaseConfig();
  return createServerClient(config.url, config.publishableKey, {
    cookieOptions: SUPABASE_COOKIE_OPTIONS,
    cookies: {
      // The library demands defined values; a page render may hand an
      // emptied cookie over as undefined, so it is normalised here — the
      // one boundary between the framework's shape and the library's.
      getAll: (keyHints?: string[]) =>
        adapter.getAll(keyHints).map((cookie) => ({ name: cookie.name, value: cookie.value ?? "" })),
      setAll: (cookies: SupabaseCookieWrite[], headers?: Record<string, string>) =>
        adapter.setAll(cookies, headers),
    },
    ...(options.fetch ? { global: { fetch: options.fetch } } : {}),
  });
}
