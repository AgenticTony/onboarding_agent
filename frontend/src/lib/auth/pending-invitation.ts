/**
 * The pending invitation: how an invitation survives the emailed link
 * (WO-10).
 *
 * A client who chooses the link over the typed code leaves the page,
 * lands on the provider, and comes back to `/auth/callback` with an auth
 * code. The invitation they were on — its token — must survive that
 * trip, and the emailed link must not carry it: the provider would then
 * hold a portal credential (the brief forbids it, and ADR-032 keeps the
 * address out of the browser for the same reason).
 *
 * So the token waits in an http-only, `__Host-`-prefixed, one-hour cookie
 * on this origin alone:
 *
 * - ``__Host-`` binds it to this host: no `Domain`, `Path=/`, `Secure` —
 *   a sibling host or a subdirectory of the origin cannot overwrite it.
 * - ``SameSite=Lax``, like the session cookie, because the link arrives
 *   as a top-level navigation from an email client and the flow's other
 *   cookies travel with it; `Lax` also keeps the cookie off cross-site
 *   POSTs.
 * - http-only, so no script reads it; the page holds its own token from
 *   its own address anyway.
 * - One hour, the life of the longest code: a sign-in that has not
 *   finished by then starts over, which is exactly what the code's own
 *   expiry demands.
 *
 * Lifecycle: written when a code is requested; kept through a refused
 * code (the person may try again) and through a dead or transiently
 * failed link (the same link works when the provider recovers); cleared
 * when the code is verified — the session that follows is the way on —
 * and left to expire on its own otherwise. Nothing cancels it early on
 * failure, because no failure means the invitation is gone.
 */

import type { SupabaseCookieAdapter, SupabaseCookieWrite } from "@/lib/supabase/client";

/** The cookie's name. `__Host-`: secure, host-only, path-rooted. */
export const PENDING_INVITATION_COOKIE = "__Host-portal-invitation";

/** The cookie's life, in seconds: one hour, like the longest code. */
export const PENDING_INVITATION_MAX_AGE_SECONDS = 3_600;

/** The marker that names the client's flow on `/auth/callback`. */
export const INVITATION_FLOW = "invitation";

/** The invitation token's exact shape: 43 URL-safe characters. */
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{43}$/;

/** The cookie's options, in one place. */
export const PENDING_INVITATION_COOKIE_OPTIONS = {
  httpOnly: true,
  secure: true,
  sameSite: "lax",
  path: "/",
} as const;

/**
 * Is this value one invitation token, exactly?
 *
 * A cookie is untrusted input: anything that is not precisely a token's
 * shape is no pending invitation, never an error and never a redirect
 * target.
 *
 * @param value - The cookie's value.
 * @returns True only for a well-formed token.
 */
export function isInvitationToken(value: string): boolean {
  return TOKEN_PATTERN.test(value);
}

/**
 * Read the pending invitation from a request's cookies.
 *
 * @param cookies - The cookies as the adapter reads them.
 * @returns The token when exactly one well-formed one is present, or
 *   null — for no cookie, an emptied cookie, or any value that is not a
 *   token's shape.
 */
export function readPendingInvitation(
  cookies: readonly { name: string; value?: string }[],
): string | null {
  const found = cookies.find(
    (cookie) => cookie.name === PENDING_INVITATION_COOKIE,
  );
  const value = found?.value ?? "";
  return value !== "" && isInvitationToken(value) ? value : null;
}

/**
 * Write the pending invitation for the link's round trip.
 *
 * @param adapter - The request's cookie adapter.
 * @param token - The invitation token, already validated by the caller.
 */
export function rememberPendingInvitation(
  adapter: SupabaseCookieAdapter,
  token: string,
): void {
  adapter.setAll([
    {
      name: PENDING_INVITATION_COOKIE,
      value: token,
      options: {
        ...PENDING_INVITATION_COOKIE_OPTIONS,
        maxAge: PENDING_INVITATION_MAX_AGE_SECONDS,
      },
    },
  ]);
}

/**
 * Clear the pending invitation: the sign-in finished, and the session is
 * the way on.
 *
 * @param adapter - The request's cookie adapter.
 */
export function clearPendingInvitation(
  adapter: SupabaseCookieAdapter,
): void {
  const clears: SupabaseCookieWrite[] = [
    {
      name: PENDING_INVITATION_COOKIE,
      value: "",
      options: { ...PENDING_INVITATION_COOKIE_OPTIONS, maxAge: 0 },
    },
  ];
  adapter.setAll(clears);
}
