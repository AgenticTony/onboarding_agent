/**
 * `/auth/callback`: exchange the PKCE code for a session, once.
 *
 * The library owns the verifier and its removal: after a definitive
 * exchange outcome — success or refusal — the verifier cookies are gone,
 * so a dead code leaves nothing replayable behind. A *transient* failure
 * (the provider unreachable, or answering 5xx) is not a definitive
 * outcome: the code was never consumed, so the exchange is retried once
 * and, if the provider is still failing, the verifier SURVIVES — opening
 * the same link again a moment later works, and the page says so. A
 * missing code never reaches the provider at all, and still clears the
 * verifier, because a half-finished flow has no future.
 *
 * WO-10 adds the client's flow: when the request carries the invitation
 * flow marker, the emailed link must bring the client back to *their*
 * invitation, and the invitation itself travels in the http-only
 * pending-invitation cookie — never in the link, where the provider
 * would hold a portal credential. The validated `next` is ignored on
 * that flow (a client has nothing at any path a link could name), and a
 * sign-in that finishes with no pending invitation lands on the client's
 * error page rather than the internal one. The internal flow is
 * untouched, whatever cookie a client flow left behind.
 */

import type { SupabaseCookieAdapter, SupabaseCookieWrite } from "@/lib/supabase/client";
import { createSupabaseClient, SUPABASE_COOKIE_OPTIONS } from "@/lib/supabase/client";
import { safeNextPath } from "./next-path";
import { INVITATION_FLOW, readPendingInvitation, clearPendingInvitation } from "./pending-invitation";

/** Where a dead code lands: a page with copy, that the user can leave. */
export const CALLBACK_ERROR_PATH = "/auth/callback/error";

/** The query that says "the provider, not the link, is the problem". */
export const UNAVAILABLE_REASON = "unavailable";

/** The unavailable landing, as one redirect target. */
const UNAVAILABLE_REDIRECT = `${CALLBACK_ERROR_PATH}?reason=${UNAVAILABLE_REASON}`; // i18n-ok: internal redirect token, never rendered

/** The client flow's error landing, with its marker and optional reason. */
const clientErrorPath = (reason?: string): string =>
  `${CALLBACK_ERROR_PATH}?flow=${INVITATION_FLOW}${reason === undefined ? "" : `&reason=${reason}`}`; // i18n-ok: internal redirect token, never rendered

/** What the route handler needs to answer the browser. */
export interface CallbackResult {
  ok: boolean;
  redirectTo: string;
}

/**
 * Resolve the redirect target against the request's own origin, and
 * refuse anything that leaves that origin.
 *
 * The second wall behind `safeNextPath`: whatever the validated path
 * says, the URL the browser is sent to must be on this origin, or the
 * target becomes `/`. This protects the route even if the path validator
 * is ever loosened again.
 *
 * @param redirectTo - The validated relative path.
 * @param requestOrigin - This request's own origin.
 * @returns The absolute URL to redirect to, on this origin.
 */
export function resolveCallbackRedirect(redirectTo: string, requestOrigin: string): URL {
  const resolved = new URL(redirectTo, requestOrigin);
  if (resolved.origin !== new URL(requestOrigin).origin) {
    return new URL("/", requestOrigin);
  }
  return resolved;
}

/**
 * Exchange `code` for a session and decide the redirect.
 *
 * @param adapter - The request's cookie adapter.
 * @param input - `code` and `next` from the query string; `flow`, when it
 *   carries the invitation flow marker, selects the client's paths;
 *   `fetch` replaces the transport (tests).
 * @returns `ok` with the validated `next` on success (the client's
 *   invitation, on the client flow); the error page (one redirect, no
 *   loop) on a missing, refused or — after one retry — transiently
 *   unexchangeable code.
 */
export async function handleAuthCallback(
  adapter: SupabaseCookieAdapter,
  input: { code: string | null; next: string | null; flow?: string | null; fetch?: typeof globalThis.fetch },
): Promise<CallbackResult> {
  const marker = input.flow === INVITATION_FLOW;
  // The client's invitation, when this is the client's flow and the
  // cookie carries one: untrusted input, judged by its shape alone.
  const pending = marker ? readPendingInvitation(adapter.getAll()) : null;
  // On the client flow `next` is ignored outright: the invitation is the
  // destination, and nothing a link could name is a client's page.
  const target = marker
    ? (pending !== null ? `/invite/${pending}` : clientErrorPath())
    : safeNextPath(input.next);
  const deadCode = marker ? clientErrorPath() : CALLBACK_ERROR_PATH;
  const unavailable = marker ? clientErrorPath(UNAVAILABLE_REASON) : UNAVAILABLE_REDIRECT;
  if (!input.code) {
    clearVerifierCookies(adapter);
    return { ok: false, redirectTo: deadCode };
  }
  const supabase = createSupabaseClient(adapter, { fetch: input.fetch });
  const first = await supabase.auth.exchangeCodeForSession(input.code);
  if (first.error !== null && isTransient(first.error)) {
    // The code was never consumed: one honest retry, then keep the
    // verifier so the same link works when the provider recovers. The
    // retry uses a fresh client — the first one's in-memory storage has
    // already dropped the verifier, while the request still carries it.
    const retryClient = createSupabaseClient(adapter, { fetch: input.fetch });
    const retry = await retryClient.auth.exchangeCodeForSession(input.code);
    if (retry.error === null) {
      clearVerifierCookies(adapter);
      if (marker) clearPendingInvitation(adapter);
      return { ok: true, redirectTo: target };
    }
    if (isTransient(retry.error)) {
      return { ok: false, redirectTo: unavailable };
    }
    // The retry's answer is definitive — the first attempt was lost in
    // transit and the code was consumed. The verifier is dead. The
    // pending invitation survives: the person may still verify by code.
    clearVerifierCookies(adapter);
    return { ok: false, redirectTo: deadCode };
  }
  if (first.error !== null) {
    // Used, expired or malformed: definitive. No session exists, the
    // library has already removed the fixed verifier, and the user lands
    // somewhere they can leave. Nothing is echoed — no code, no detail.
    // The pending invitation survives here too, for the same reason.
    clearVerifierCookies(adapter);
    return { ok: false, redirectTo: deadCode };
  }
  // The library removes its own verifier on success; the per-flow slots
  // and the flow index linger until sign-out. Sweep them here so a
  // finished sign-in leaves nothing pending behind — and on the client
  // flow the invitation's cookie goes with them: the session is the way
  // on, and the page holds its own token from its own address.
  clearVerifierCookies(adapter);
  if (marker) clearPendingInvitation(adapter);
  return { ok: true, redirectTo: target };
}

/** Is this exchange failure the provider's, not the code's? */
function isTransient(error: { status?: number }): boolean {
  const status = error.status ?? 0;
  return status === 0 || status >= 500;
}

/**
 * Clear every PKCE verifier cookie the request carries.
 *
 * The library removes its own on an exchange; this covers the paths where
 * no exchange runs at all.
 */
function clearVerifierCookies(adapter: SupabaseCookieAdapter): void {
  const stale = adapter
    .getAll()
    .map((cookie) => cookie.name)
    .filter((name) => name.endsWith("-code-verifier"));
  if (stale.length === 0) return;
  const clears: SupabaseCookieWrite[] = stale.map((name) => ({
    name,
    value: "",
    options: { ...SUPABASE_COOKIE_OPTIONS, maxAge: 0 },
  }));
  adapter.setAll(clears);
}
