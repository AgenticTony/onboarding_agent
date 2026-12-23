/**
 * The client's sign-in by emailed code: the cores of the two route
 * handlers (WO-10 AC-2, ADR-032).
 *
 * The client never types or edits an address. The page sends only its
 * invitation token; this core asks the portal for the invited address
 * (the address route, server to server — never the browser bridge) and
 * calls the provider for that address alone, creating the client's
 * sign-in identity at the first request. The six-digit code the person
 * types is verified here, on the server, for that address alone.
 *
 * The order of operations is the contract, and it mirrors
 * `sign-in-route.ts`:
 *
 * 1. The origin check — a forged cross-site POST must never reach the
 *    address route, the provider or the email pipeline.
 * 2. A strict Zod body: `{ token }` for the code, `{ token, code }` for
 *    the verify — an `email` field is refused, because a caller who
 *    could name a mailbox must not be able to.
 * 3. The deployment's own origin — without it the emailed link has
 *    nowhere honest to land, and neither the backend nor the provider
 *    is reached.
 * 4. The address route. Anything but a 200 carrying one address is one
 *    refusal: the invitation is not signable, and the provider is never
 *    called for it.
 * 5. The provider. `shouldCreateUser: true` is written out, never
 *    relied on as a default — creating the identity is the point. The
 *    emailed link's destination is this origin's `/auth/callback` with
 *    the flow marker, and nothing else: no portal credential travels in
 *    it. A resend refused inside the provider's window carries the
 *    seconds the provider named; everything else the provider refuses is
 *    one uniform answer, so the page can never tell a person why.
 *
 * What each route writes: the code request leaves the invitation in the
 * pending-invitation cookie (http-only, `__Host-`, one hour) together
 * with the PKCE verifier the library stores for the link; the verify
 * clears both — the session that follows is the way on — and keeps them
 * through a wrong code, because the person may try again.
 *
 * Nothing logs the address, the token or the code: the caller's request
 * id correlates a line if one is ever needed.
 */

import { z } from "zod";

import { getDictionary } from "@/i18n";
import { checkOrigin } from "@/lib/api/origin";
import { errorResponse, okResponse } from "@/lib/api/errors";
import {
  fetchInvitationAddress,
  type InvitationAddressFailure,
} from "@/lib/api/invitation-address";
import { RESEND_WINDOW_SECONDS } from "@/lib/api/invitation";
import { deploymentOrigin } from "@/lib/utils/settings";
import type { SupabaseCookieAdapter } from "@/lib/supabase/client";
import { createSupabaseClient, SUPABASE_COOKIE_OPTIONS } from "@/lib/supabase/client";
import {
  clearPendingInvitation,
  INVITATION_FLOW,
  rememberPendingInvitation,
} from "./pending-invitation";

export { RESEND_WINDOW_SECONDS };
export { INVITATION_FLOW };

/** The token's exact shape: 43 URL-safe characters. */
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{43}$/;

/** The code's exact shape: six digits, nothing else. */
const CODE_PATTERN = /^[0-9]{6}$/;

/** The request-code body: the token, and nothing else. */
const CodeBody = z.strictObject({
  token: z.string().regex(TOKEN_PATTERN),
});

/** The verify body: the token and the six-digit code, and nothing else. */
const VerifyBody = z.strictObject({
  token: z.string().regex(TOKEN_PATTERN),
  code: z.string().regex(CODE_PATTERN),
});

/** What a provider error lets us classify honestly. */
interface ProviderError {
  status?: number;
  code?: string;
  message?: string;
}

/**
 * The provider's own words for a resend inside its window ("you can only
 * request this after 42 seconds"). The same error code, without a number,
 * is the project's hourly email cap, whose end nobody knows.
 */
const RESEND_WAIT = /\bafter (\d{1,5}) seconds?\b/i;

/**
 * The emailed link's destination: this origin's callback, with the flow
 * marker that brings the client back to their invitation, and nothing
 * else — the token never travels in it.
 *
 * @param origin - The deployment's origin, already validated.
 * @returns The absolute callback URL.
 */
export function invitationCallbackUrl(origin: string): string {
  const callback = new URL("/auth/callback", origin);
  callback.searchParams.set("flow", INVITATION_FLOW);
  return callback.href;
}

/**
 * An adapter that holds the library's writes back until they are wanted.
 *
 * The library stores a new link verifier before it asks the provider, over
 * the one an earlier email's link still needs. When the provider then
 * refuses — a second request inside its window — that earlier link is the
 * only one the client has, so the refused request must leave the browser
 * exactly as it was.
 *
 * @param adapter - The request's cookie adapter.
 * @returns The adapter to give the library, and `commit` to apply what it
 *   wrote.
 */
function stagedAdapter(adapter: SupabaseCookieAdapter): {
  adapter: SupabaseCookieAdapter;
  commit: () => void;
} {
  const jar = new Map(adapter.getAll().map(({ name, value }) => [name, value ?? ""]));
  const held: Parameters<SupabaseCookieAdapter["setAll"]>[] = [];
  return {
    adapter: {
      getAll: () => [...jar].map(([name, value]) => ({ name, value })),
      setAll: (cookies, headers) => {
        held.push([cookies, headers]);
        for (const { name, value } of cookies) {
          if (value === "") jar.delete(name);
          else jar.set(name, value);
        }
      },
    },
    commit: () => {
      for (const [cookies, headers] of held) adapter.setAll(cookies, headers);
    },
  };
}

/**
 * Handle one request for a sign-in code.
 *
 * @param adapter - The request's cookie adapter.
 * @param input - The inbound `Origin` header, the raw body object, the
 *   inbound headers (for the platform's vouching address), and `fetch` to
 *   replace the transports (tests).
 * @returns The JSON response: `{ ok: true }` with the pending invitation
 *   and the verifier written, or a refusal in the one error shape.
 */
export async function handleInvitationCodeRoute(
  adapter: SupabaseCookieAdapter,
  input: {
    origin: string | null;
    body?: unknown;
    headers: Headers;
    fetch?: typeof globalThis.fetch;
  },
): Promise<Response> {
  const copy = getDictionary("en").inviteRoute;
  if (!checkOrigin("POST", new Headers(input.origin === null ? {} : { origin: input.origin }))) {
    return errorResponse(403, "forbidden", copy.originRefused);
  }
  const parsed = CodeBody.safeParse(input.body ?? {});
  if (!parsed.success) {
    return errorResponse(422, "validation_error", copy.invalidBody);
  }
  const origin = deploymentOrigin();
  if (origin === null) {
    // Fail closed: without a configured origin the emailed link has
    // nowhere honest to land, and neither the backend nor the provider
    // is reached.
    return errorResponse(503, "service_unavailable", copy.providerUnavailable);
  }
  const address = await fetchInvitationAddress({
    token: parsed.data.token,
    headers: input.headers,
    fetch: input.fetch,
  });
  if (!address.ok) {
    // The provider is never called for an invitation the portal did not
    // answer.
    return addressRefusal(address);
  }
  let result: { error: ProviderError | null };
  const staged = stagedAdapter(adapter);
  try {
    const supabase = createSupabaseClient(staged.adapter, { fetch: input.fetch });
    result = await supabase.auth.signInWithOtp({
      email: address.email,
      options: {
        emailRedirectTo: invitationCallbackUrl(origin),
        // Written out, never a default: the first request creates the
        // client's sign-in identity (ADR-032).
        shouldCreateUser: true,
      },
    });
  } catch {
    // A deployment without its Supabase settings fails closed in the one
    // error shape, never a 500, and the provider was not reached.
    return errorResponse(503, "service_unavailable", copy.providerUnavailable);
  }
  if (result.error !== null) {
    return providerRefusal(result.error, { code: "code_not_sent", message: copy.codeNotSent });
  }
  staged.commit();
  // The invitation now waits for the link, beside the verifier the
  // library stored for it; the typed code needs neither to be remembered
  // by the page.
  rememberPendingInvitation(adapter, parsed.data.token);
  return okResponse({ ok: true });
}

/**
 * Handle one verification of the typed code.
 *
 * @param adapter - The request's cookie adapter.
 * @param input - The inbound `Origin` header, the raw body object, and
 *   `fetch` to replace the transports (tests).
 * @returns The JSON response: `{ ok: true }` with the session the library
 *   stored and nothing pending left, or a refusal in the one error shape.
 */
export async function handleInvitationVerifyRoute(
  adapter: SupabaseCookieAdapter,
  input: {
    origin: string | null;
    body?: unknown;
    headers: Headers;
    fetch?: typeof globalThis.fetch;
  },
): Promise<Response> {
  const copy = getDictionary("en").inviteRoute;
  if (!checkOrigin("POST", new Headers(input.origin === null ? {} : { origin: input.origin }))) {
    return errorResponse(403, "forbidden", copy.originRefused);
  }
  const parsed = VerifyBody.safeParse(input.body ?? {});
  if (!parsed.success) {
    return errorResponse(422, "validation_error", copy.invalidBody);
  }
  const address = await fetchInvitationAddress({
    token: parsed.data.token,
    headers: input.headers,
    fetch: input.fetch,
  });
  if (!address.ok) {
    return addressRefusal(address);
  }
  let result: { error: ProviderError | null };
  try {
    const supabase = createSupabaseClient(adapter, { fetch: input.fetch });
    result = await supabase.auth.verifyOtp({
      email: address.email,
      token: parsed.data.code,
      type: "email",
    });
  } catch {
    return errorResponse(503, "service_unavailable", copy.providerUnavailable);
  }
  if (result.error !== null) {
    // A wrong or expired code keeps everything pending: the person may
    // try again, and the link still works.
    return providerRefusal(result.error, { code: "code_rejected", message: copy.codeRejected });
  }
  // A finished sign-in leaves nothing pending: the verifier cookies the
  // flow no longer needs are swept, and the invitation's cookie goes with
  // them — the session is the way on.
  clearVerifierCookies(adapter);
  clearPendingInvitation(adapter);
  return okResponse({ ok: true });
}

/**
 * Map an address call without an address to the response the page shows.
 *
 * A refused invitation is one answer that names no condition. A limit and
 * an outage are not about the invitation, and are never called a refusal:
 * a client with a good link would be told it is a bad one.
 *
 * @param failure - Why there is no address.
 * @returns The JSON response in the one error shape.
 */
function addressRefusal(failure: InvitationAddressFailure): Response {
  const copy = getDictionary("en").inviteRoute;
  if (failure.reason === "rate-limited") {
    return errorResponse(
      429, "rate_limited", copy.rateLimited,
      failure.retryAfter === undefined ? {} : { "retry-after": String(failure.retryAfter) },
    );
  }
  if (failure.reason === "unavailable") {
    return errorResponse(503, "service_unavailable", copy.providerUnavailable);
  }
  return errorResponse(403, "invitation_refused", copy.invitationRefused);
}

/**
 * Map one provider refusal to the response the page shows.
 *
 * Three honest categories, and no more: a rate limit, an outage
 * (unreachable or 5xx — equally true for every address, and the page says
 * so), and everything else as one uniform refusal that never names the
 * reason.
 *
 * Two codes are rate limits. `over_email_send_rate_limit` is the resend
 * window for one address, and its message names the seconds left; the
 * hourly email cap shares the code and names none.
 * `over_request_rate_limit` is too many requests from one network address
 * and names none either. The waiting time is passed on when the provider
 * gave one, and never invented.
 *
 * @param error - The library's error: a status, a code and a message. The
 *   message is only ever read for its number.
 * @param refusal - The route's own uniform refusal.
 * @returns The JSON response in the one error shape.
 */
function providerRefusal(
  error: ProviderError,
  refusal: { code: string; message: string },
): Response {
  const copy = getDictionary("en").inviteRoute;
  const status = error.status ?? 0;
  if (status === 0 || status >= 500) {
    return errorResponse(503, "service_unavailable", copy.providerUnavailable);
  }
  if (error.code === "over_email_send_rate_limit" || error.code === "over_request_rate_limit") {
    const named = RESEND_WAIT.exec(error.message ?? "")?.[1];
    return errorResponse(
      429, "rate_limited", copy.rateLimited,
      // The provider rounds the seconds down: one more is never too early.
      named === undefined ? {} : { "retry-after": String(Number(named) + 1) },
    );
  }
  return errorResponse(403, refusal.code, refusal.message);
}

/**
 * Clear every PKCE verifier cookie the request carries.
 *
 * The library removes the one it knows about; this covers the per-flow
 * slots and the index a link-based flow leaves behind, so a sign-in
 * finished by typed code leaves nothing replayable.
 *
 * @param adapter - The request's cookie adapter.
 */
function clearVerifierCookies(adapter: SupabaseCookieAdapter): void {
  const stale = adapter
    .getAll()
    .map((cookie) => cookie.name)
    .filter((name) => name.endsWith("-code-verifier"));
  if (stale.length === 0) return;
  adapter.setAll(
    stale.map((name) => ({
      name,
      value: "",
      options: { ...SUPABASE_COOKIE_OPTIONS, maxAge: 0 },
    })),
  );
}
