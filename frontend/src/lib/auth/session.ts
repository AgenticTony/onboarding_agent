/**
 * The one place a session is read.
 *
 * A route never calls the library directly: it reads the session here and
 * gets either a verified server-side access token or `null`. The cookie is
 * untrusted input, and four rules govern it:
 *
 * - Expiry is judged from the token itself, before the library is asked.
 *   Nothing here calls `getSession`, which would refresh an expired
 *   token — right when the proxy owns refreshing, wrong on a read-only
 *   surface (the shells), where the write would be dropped and the
 *   browser would keep a refresh token the provider has already rotated.
 *   An expired token is no session here.
 * - The session cookie is read in both of its forms: the library stores a
 *   large session as chunks (`sb-…-auth-token.0`, `.1`, …) and leaves the
 *   unchunked name behind with an empty value after a chunked refresh. A
 *   session is joined from its chunks whenever the unchunked cookie is
 *   absent or empty.
 * - A token that cannot be verified LOCALLY — its header does not name
 *   the asymmetric algorithm and key id the project signs with — is no
 *   session before the provider is asked anything, and a token whose
 *   signature or expiry is REFUSED is no session either.
 * - Anything else that goes wrong is the service, not the visitor: a
 *   misconfigured setting ({@link SupabaseSettingsError}) and a key set
 *   that cannot be fetched ({@link SessionUnverifiableError}) throw, and
 *   the callers answer 503 or "unreachable", never "no session" — the
 *   visitor is signed in and the service is what is broken. Every other
 *   failure of an untrusted cookie is "no session", logged by class and
 *   never by value: one crafted cookie must not be a 500 on every route.
 */

import { createSupabaseClient, type SupabaseCookieAdapter } from "@/lib/supabase/client";
import { SupabaseSettingsError } from "@/lib/utils/settings";

/** What the bridge and the shells need from a session. */
export interface SessionTokens {
  accessToken: string;
}

/**
 * The session's access token could not be verified because the project's
 * signing keys could not be obtained — a retryable outage, not a refusal.
 */
export class SessionUnverifiableError extends Error {
  constructor() {
    super("The session could not be verified because the signing keys could not be fetched."); // i18n-ok: operator log message; the user sees dictionary copy
    this.name = "SessionUnverifiableError"; // i18n-ok: exception class name, never rendered
  }
}

/** A second of slack for clocks that disagree. */
const EXPIRY_SLACK_SECONDS = 1;

/** The session cookie's namespace: the storage key and its chunked forms. */
const SESSION_COOKIE = /^sb-.+-auth-token$/;
const CHUNKED_SESSION_COOKIE = /^sb-.+-auth-token\.\d+$/;

/**
 * Is there a session cookie of any form in these cookies?
 *
 * A cookie-presence check only — no network, no verification, no access
 * decision. The unchunked name counts only when it carries a value,
 * because a cleared or chunked refresh leaves it behind empty; a chunk
 * always counts. It exists so a visitor with nothing to their name is
 * redirected before the loading boundary, and it must never be used to
 * decide anything about membership.
 */
export function hasSessionCookie(cookies: readonly { name: string; value?: string }[]): boolean {
  // A page render hands an emptied cookie over as { name } with the value
  // undefined (a route handler hands over ""), so the value is read as
  // missing-or-empty, never as present.
  return cookies.some(
    (cookie) =>
      CHUNKED_SESSION_COOKIE.test(cookie.name) ||
      (SESSION_COOKIE.test(cookie.name) && (cookie.value ?? "") !== ""),
  );
}

/** The library's error name for a token IT refused (signature or expiry). */
const INVALID_JWT_ERROR = "AuthInvalidJwtError"; // i18n-ok: provider error-class token, not copy

/** The JWT separator: three dot-separated base64url segments. */
const JWT_SEPARATOR = "."; // i18n-ok: JWT structure token, not copy

/** Does this cookie name belong to the session cookie's namespace? */
export function isSessionCookieName(name: string): boolean {
  return SESSION_COOKIE.test(name) || CHUNKED_SESSION_COOKIE.test(name);
}

/**
 * Read the session's verified access token for this request.
 *
 * @param adapter - The request's cookie adapter.
 * @param options - `fetch` replaces the transport (tests).
 * @returns The access token, or null when there is no session, the token
 *   has expired (the proxy owns refreshing), or the token does not verify.
 * @throws SupabaseSettingsError when the Supabase settings are missing or
 *   invalid, and SessionUnverifiableError when the signing keys could not
 *   be obtained — deployment faults, not session states. Nothing else
 *   leaves this function: an untrusted cookie cannot be a 500.
 */
export async function readSession(
  adapter: SupabaseCookieAdapter,
  options: { fetch?: typeof globalThis.fetch } = {},
): Promise<SessionTokens | null> {
  const stored = readStoredSession(adapter);
  if (stored === null) return null;
  if (stored.expiresAt !== null && stored.expiresAt <= Math.floor(Date.now() / 1000) + EXPIRY_SLACK_SECONDS) {
    // Expired on its face: no library call, no refresh — the proxy owns
    // refreshing, and a read-only surface must not burn the refresh token.
    // (The token is also passed to `getClaims` explicitly below, which
    // never refreshes; this guard keeps the stored word decisive.)
    return null;
  }
  if (!isLocallyVerifiableToken(stored.accessToken)) {
    // The project signs asymmetrically with a key id; a token that does
    // not say so cannot be verified here, and asking the provider about
    // it would burn calls on a cookie we already distrust.
    return null;
  }
  const supabase = createSupabaseClient(adapter, options);
  let claims: Awaited<ReturnType<typeof supabase.auth.getClaims>>;
  try {
    claims = await supabase.auth.getClaims(stored.accessToken);
  } catch (error) {
    // The library rethrows plain errors (a malformed part, invalid UTF-8)
    // for tokens with a plausible shape. An untrusted cookie is never a
    // 500: log the class — never the value — and treat it as no session.
    if (error instanceof SupabaseSettingsError || error instanceof SessionUnverifiableError) throw error;
    console.error(`session read failed: ${error instanceof Error ? error.constructor.name : "unknown error"}`); // i18n-ok: operator log by error class, never a value from the cookie
    return null;
  }
  if (claims.error !== null) {
    // A refusal of THIS token is no session: the library's invalid-JWT
    // verdict, or the provider answering 401/403 when it is asked about
    // a token whose key id the project does not publish — a forged key
    // id is a refused token, not a missing key set. Anything else means
    // the keys could not be obtained (404, 429, 500, no answer).
    const status = (claims.error as { status?: number }).status;
    if (claims.error.name === INVALID_JWT_ERROR || status === 401 || status === 403) {
      return null;
    }
    throw new SessionUnverifiableError();
  }
  if (!claims.data) return null;
  return { accessToken: stored.accessToken };
}

/**
 * Can this token be verified locally at all?
 *
 * The library's own condition for local verification: an asymmetric
 * algorithm (RS256 or ES256) and a key id. A header that is not JSON, or
 * names anything else, is refused here — before the provider is asked
 * anything.
 */
function isLocallyVerifiableToken(token: string): boolean {
  const parts = token.split(JWT_SEPARATOR);
  if (parts.length !== 3) return false;
  try {
    const header = JSON.parse(Buffer.from(parts[0] ?? "", "base64url").toString("utf8")) as {
      alg?: unknown;
      kid?: unknown;
    };
    return (
      (header.alg === "RS256" || header.alg === "ES256") &&
      typeof header.kid === "string" && header.kid !== ""
    );
  } catch {
    return false;
  }
}

/** What the stored session cookie itself claims, before any library call. */
interface StoredSession {
  accessToken: string;
  expiresAt: number | null;
}

/**
 * Read the session cookie directly — unchunked or chunked, base64url
 * decoded — and take its own word for the access token and expiry.
 *
 * Nothing here trusts the values beyond deciding whether to ask the
 * library: the token is verified by `getClaims` afterwards.
 */
function readStoredSession(adapter: SupabaseCookieAdapter): StoredSession | null {
  const cookies = adapter.getAll().map((cookie) => ({ name: cookie.name, value: cookie.value ?? "" }));
  const value = sessionCookieValue(cookies);
  if (value === null || value === "") return null;
  let decoded: string = value;
  if (decoded.startsWith("base64-")) {
    try {
      decoded = Buffer.from(decoded.slice("base64-".length), "base64url").toString("utf8");
    } catch {
      return null;
    }
  }
  try {
    const session = JSON.parse(decoded) as { access_token?: unknown; expires_at?: unknown };
    if (typeof session.access_token !== "string" || session.access_token === "") return null;
    return {
      accessToken: session.access_token,
      expiresAt: typeof session.expires_at === "number" ? session.expires_at : null,
    };
  } catch {
    return null;
  }
}

/**
 * The session cookie's value, in whichever form the library stored it.
 *
 * The unchunked cookie wins only when it carries a value; a chunked
 * session is joined from its ordered chunks (`base` `.0`, `.1`, …),
 * which is the form a refresh above the chunk size leaves behind.
 */
function sessionCookieValue(cookies: Array<{ name: string; value?: string }>): string | null {
  // The value is read as missing-or-empty: a page render hands an emptied
  // cookie over as { name } (value undefined), and `.startsWith` on that
  // would throw.
  const unchunked = cookies.find((cookie) => (cookie.value ?? "") !== "" && SESSION_COOKIE.test(cookie.name));
  if (unchunked !== undefined) return unchunked.value ?? "";
  const chunked = cookies.filter((cookie) => CHUNKED_SESSION_COOKIE.test(cookie.name));
  if (chunked.length === 0) return null;
  return chunked
    .slice()
    .sort((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }))
    .map((cookie) => cookie.value ?? "")
    .join("");
}
