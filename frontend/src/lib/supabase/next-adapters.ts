/**
 * The framework adapters: Next.js cookie surfaces as `SupabaseCookieAdapter`.
 *
 * Keep these thin. Everything with logic in it takes an adapter and a
 * `fetch`, so it can be tested without a server; these files are the only
 * place Next's own cookie objects appear.
 */

import type { ReadonlyRequestCookies } from "next/dist/server/web/spec-extension/adapters/request-cookies";
import type { ResponseCookie } from "next/dist/compiled/@edge-runtime/cookies";

import type { SupabaseCookieAdapter, SupabaseCookieWrite } from "./client";

/**
 * Headers the library hands over with a cookie write (cache prevention),
 * collected until the response exists to carry them.
 */
export type PendingHeaders = Headers;

/**
 * Adapt the `cookies()` store of a route handler or server action.
 *
 * Writes land on the outgoing response through Next's own cookie store;
 * the options the library chooses (including the factory's http-only set)
 * are passed straight through, because Next's `ResponseCookie` accepts the
 * same names (`httpOnly`, `sameSite`, `secure`, `path`, `maxAge`). The
 * cache-prevention headers the library passes beside a write are
 * collected, and the route stamps them with {@link applyPendingHeaders}.
 *
 * @param store - The awaited `cookies()` store of this request.
 * @returns The adapter the auth helpers take, and the pending headers.
 */
export function routeCookieAdapter(store: ReadonlyRequestCookies): {
  adapter: SupabaseCookieAdapter;
  pendingHeaders: PendingHeaders;
} {
  const pendingHeaders = new Headers();
  const adapter: SupabaseCookieAdapter = {
    getAll: () => store.getAll().map(({ name, value }) => ({ name, value: value ?? "" })),
    setAll: (cookies: SupabaseCookieWrite[], headers?: Record<string, string>) => {
      for (const { name, value, options } of cookies) {
        store.set(name, value, options as Partial<ResponseCookie>);
      }
      for (const [name, value] of Object.entries(headers ?? {})) {
        pendingHeaders.set(name, value);
      }
    },
  };
  return { adapter, pendingHeaders };
}

/**
 * Stamp the library's pending headers onto the response being returned.
 *
 * Never overwrites a header the response already carries.
 *
 * @param response - The response the route is about to return.
 * @param pendingHeaders - What the cookie adapter collected.
 */
export function applyPendingHeaders(response: Response, pendingHeaders: PendingHeaders): void {
  for (const [name, value] of pendingHeaders.entries()) {
    if (!response.headers.has(name)) response.headers.set(name, value);
  }
}

/**
 * Adapt the request cookies and the response cookies of the proxy.
 *
 * The proxy's contract (from the library's own Next.js guide): writes go
 * onto the *current* request, so downstream handlers see the refreshed
 * cookies, and onto the response the caller will return — which is why the
 * response is rebuilt once per `setAll` batch and never beside it. The
 * batch, not one cookie at a time: a refreshed session can span several
 * cookies (chunks and removals), and each rebuild would otherwise drop
 * every earlier `Set-Cookie` of the batch but the last. The headers the
 * library passes beside a write are handed to the caller too.
 *
 * @param getAll - Reads the request's cookies.
 * @param applyBatch - Applies one whole write batch and its headers: to
 *   the request's cookie view and to the mutable response.
 * @returns The adapter.
 */
export function proxyCookieAdapter(
  getAll: () => Array<{ name: string; value: string }>,
  applyBatch: (cookies: SupabaseCookieWrite[], headers?: Record<string, string>) => void,
): SupabaseCookieAdapter {
  return {
    getAll: () => getAll(),
    setAll: applyBatch,
  };
}

/**
 * Adapt a read-only surface: a server component that must never write.
 *
 * The proxy refreshes the session before any component renders; a shell
 * that finds an expired session was missed by the proxy and must not try
 * to write cookies mid-render (Next refuses writes from server
 * components). The write is dropped — documented, deliberate.
 *
 * @param getAll - Reads the request's cookies.
 * @returns An adapter whose writes are no-ops.
 */
export function readOnlyCookieAdapter(
  getAll: () => Array<{ name: string; value?: string }>,
): SupabaseCookieAdapter {
  return {
    getAll: () => getAll().map(({ name, value }) => ({ name, value: value ?? "" })),
    setAll: () => undefined,
  };
}
