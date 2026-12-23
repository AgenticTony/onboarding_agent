/**
 * The one server-side call the client's sign-in makes to the backend
 * directly (WO-10, ADR-032): the invited address of the invitation whose
 * token the page holds.
 *
 * This call cannot go through the bridge, because the address route is
 * deliberately not in the browser bridge's allowlist — the address must
 * never reach a browser — and because the request happens before any
 * session exists to attach. So it lives here, beside the bridge, with the
 * same disciplines:
 *
 * - The path is a constant. Nothing from the request shapes it: not the
 *   token, not a header, not a redirect. The token travels in the body
 *   alone, and a redirect is an error, never something to follow.
 * - No session token and no cookie is attached. The bridge's own trust
 *   pair crosses when configured — `X-Portal-Client-Address` with
 *   `X-Portal-Bridge-Secret` — so the route stays behind the backend's
 *   per-client rate limits. Without the secret neither header is sent,
 *   exactly as the bridge behaves.
 * - The call is bounded by a timeout this module names. An answer without
 *   an address says which of three things happened — the portal refused the
 *   invitation, a limit was reached, or the portal could not answer — and
 *   never which condition refused it. The address itself is never logged.
 */

import { apiBaseUrl, bridgeSecret, type Env } from "@/lib/utils/settings";

/** The address route: a constant, never built from input. */
export const INVITATION_ADDRESS_PATH = "/api/v1/invitations/address";

/** The bound on one address call, in milliseconds. */
export const INVITATION_ADDRESS_TIMEOUT_MS = 4_000;

/**
 * Why there is no address. Only the portal's own "no such invitation" is a
 * refusal; a limit (with its waiting time when one was named) and an outage
 * say nothing about the invitation.
 */
export type InvitationAddressFailure =
  | { ok: false; reason: "refused" }
  | { ok: false; reason: "rate-limited"; retryAfter?: number }
  | { ok: false; reason: "unavailable" };

/** What an address call comes back with: an address, or why there is none. */
export type InvitationAddressResult =
  | { ok: true; email: string }
  | InvitationAddressFailure;

/** An address shape loose enough for every honest mailbox, tight enough
 * to refuse a page of HTML or a number: one @, non-empty parts, a dot in
 * the domain, no whitespace. */
const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/**
 * Ask the backend for the invited address of one invitation token.
 *
 * @param input - `token` is the invitation token, sent in the body alone;
 *   `headers` are the inbound browser request's headers, read only for
 *   the platform's vouching address; `env` overrides the process
 *   environment (tests); `fetch` replaces the transport (tests);
 *   `timeoutMs` overrides the named bound (tests).
 * @returns The address when the backend answered 200 with one; otherwise
 *   why there is none. A 404 or a 422 is the portal's refusal, a 429 a
 *   limit, and everything else — unreachable, timed out, broken, malformed
 *   — an outage.
 */
export async function fetchInvitationAddress(input: {
  token: string;
  headers: Headers;
  env?: Env;
  fetch?: typeof globalThis.fetch;
  timeoutMs?: number;
}): Promise<InvitationAddressResult> {
  const controller = new AbortController();
  const timeout = setTimeout(
    () => controller.abort(), input.timeoutMs ?? INVITATION_ADDRESS_TIMEOUT_MS);
  let body: unknown;
  try {
    const response = await (input.fetch ?? globalThis.fetch)(
      `${apiBaseUrl(input.env)}${INVITATION_ADDRESS_PATH}`,
      {
        method: "POST",
        headers: addressHeaders(input.headers, input.env),
        body: JSON.stringify({ token: input.token }),
        redirect: "error",
        cache: "no-store",
        signal: controller.signal,
      },
    );
    if (!response.ok) {
      return failureOf(response);
    }
    // Read inside the bound: headers that arrive before a body that never
    // does must not hold the request open.
    body = await response.json();
  } catch {
    // Unreachable, aborted at the bound, not JSON, or a redirect refused:
    // one outage. Nothing is logged — the token and the address are personal
    // data, and the caller's request id correlates a line if one is ever
    // needed.
    return { ok: false, reason: "unavailable" };
  } finally {
    clearTimeout(timeout);
  }
  if (typeof body !== "object" || body === null) {
    return { ok: false, reason: "unavailable" };
  }
  const email = (body as { email?: unknown }).email;
  if (typeof email !== "string" || !EMAIL_SHAPE.test(email)) {
    return { ok: false, reason: "unavailable" };
  }
  return { ok: true, email };
}

/**
 * Why an answer that is not a success carries no address.
 *
 * @param response - The backend's answer, its body unread.
 * @returns The failure; the waiting time only when the header holds whole
 *   seconds.
 */
function failureOf(response: Response): InvitationAddressFailure {
  if (response.status === 404 || response.status === 422) {
    return { ok: false, reason: "refused" };
  }
  if (response.status !== 429) return { ok: false, reason: "unavailable" };
  const named = response.headers.get("retry-after") ?? "";
  return /^\d{1,6}$/.test(named)
    ? { ok: false, reason: "rate-limited", retryAfter: Number(named) }
    : { ok: false, reason: "rate-limited" };
}

/**
 * The headers the address call sends: the bridge's own pair, nothing else.
 *
 * @param inbound - The browser request's headers. Only the platform's
 *   vouching address headers are read, in the bridge's order of
 *   preference, and only when the shared secret is configured.
 * @param env - The environment to read the secret from.
 * @returns The headers for the upstream call, never carrying a session.
 */
function addressHeaders(inbound: Headers, env: Env | undefined): Headers {
  const headers = new Headers({
    accept: "application/json",
    "content-type": "application/json",
  });
  const secret = bridgeSecret(env);
  if (secret !== null) {
    const address =
      inbound.get("x-vercel-forwarded-for") ??
      inbound.get("x-forwarded-for") ??
      inbound.get("x-real-ip");
    if (address !== null) headers.set("x-portal-client-address", address);
    headers.set("x-portal-bridge-secret", secret);
  }
  return headers;
}
