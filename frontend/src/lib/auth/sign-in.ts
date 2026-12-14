/**
 * The magic-link request: the only way an internal user starts a session.
 *
 * The provider sends the email; this application sends none, ever. The
 * link lands on `/auth/callback` of this origin with the PKCE verifier
 * cookie the request below writes. `shouldCreateUser: false` because an
 * internal user exists before they are invited to sign in — an unknown
 * address must not mint an identity.
 */

import type { SupabaseCookieAdapter } from "@/lib/supabase/client";
import { createSupabaseClient } from "@/lib/supabase/client";

/** What a sign-in attempt can come back with. */
export type MagicLinkResult =
  | { ok: true }
  | { ok: false; reason: "provider-answered-error" }
  | { ok: false; reason: "provider-unreachable" };

/**
 * Ask the provider to email one magic link.
 *
 * The result distinguishes reachability, never refusal: an answer from the
 * provider — refusal included — is `provider-answered-error`, because
 * whether an address is known is the provider's secret; a provider that
 * could not be reached at all is `provider-unreachable`, which is true for
 * every address alike and may honestly be shown.
 *
 * @param adapter - The request's cookie adapter: the PKCE verifier is
 *   written through it, http-only like every session cookie.
 * @param input - The validated email address; `callbackUrl` is the absolute
 *   `/auth/callback` URL of this origin; `fetch` replaces the transport
 *   (tests).
 * @returns `ok`, or the reachability of the provider.
 */
export async function requestMagicLink(
  adapter: SupabaseCookieAdapter,
  input: { email: string; callbackUrl: string; fetch?: typeof globalThis.fetch },
): Promise<MagicLinkResult> {
  const supabase = createSupabaseClient(adapter, { fetch: input.fetch });
  const { error } = await supabase.auth.signInWithOtp({
    email: input.email,
    options: {
      emailRedirectTo: input.callbackUrl,
      shouldCreateUser: false,
    },
  });
  if (error) {
    // auth-js marks a transport failure (network down, timeout) with
    // status 0; everything else is an answer the provider gave.
    const status = (error as { status?: number }).status;
    return { ok: false, reason: status === 0 ? "provider-unreachable" : "provider-answered-error" };
  }
  return { ok: true };
}
