/**
 * The core of `POST /auth/sign-in`, without the framework.
 *
 * Order of operations is the contract: the origin check first (a forged
 * cross-site POST must never reach the provider or the email pipeline),
 * then validation, then the magic-link request. The answer is JSON in the
 * backend's one error shape so the browser parses one shape everywhere.
 */

import { z } from "zod";

import { getDictionary } from "@/i18n";
import { checkOrigin } from "@/lib/api/origin";
import { errorResponse, okResponse } from "@/lib/api/errors";
import { deploymentOrigin } from "@/lib/utils/settings";
import type { SupabaseCookieAdapter } from "@/lib/supabase/client";
import { requestMagicLink, type MagicLinkResult } from "./sign-in";

/** The request body: one email and nothing else, as on the backend. */
const SignInBody = z.strictObject({
  email: z.string().trim().min(3).max(254).pipe(z.email()),
});

/**
 * Handle one sign-in request.
 *
 * @param adapter - The request's cookie adapter.
 * @param input - The inbound `Origin` header (already read by the route),
 *   the raw body object, and `fetch` to replace the transport (tests).
 * @returns The JSON response to return, in the one error shape on refusal.
 */
export async function handleSignInRoute(
  adapter: SupabaseCookieAdapter,
  input: { origin: string | null; body?: unknown; fetch?: typeof globalThis.fetch },
): Promise<Response> {
  if (!checkOrigin("POST", new Headers(input.origin === null ? {} : { origin: input.origin }))) {
    return errorResponse(403, "forbidden", getDictionary("en").signInRoute.originRefused);
  }
  const parsed = SignInBody.safeParse(input.body ?? {});
  if (!parsed.success) {
    return errorResponse(422, "validation_error", getDictionary("en").signInRoute.invalidEmail);
  }
  const origin = deploymentOrigin();
  if (!origin) {
    // Fail closed: without a configured origin the magic link has nowhere
    // honest to land.
    return errorResponse(503, "service_unavailable", getDictionary("en").signInRoute.originUnconfigured);
  }
  let result: MagicLinkResult;
  try {
    result = await requestMagicLink(adapter, {
      email: parsed.data.email,
      callbackUrl: `${origin}/auth/callback`,
      fetch: input.fetch,
    });
  } catch {
    // A misconfigured deployment (missing Supabase settings) fails closed
    // in the one error shape, never a 500.
    return errorResponse(503, "service_unavailable", getDictionary("en").signInRoute.providerUnavailable);
  }
  if (result.ok === false && result.reason === "provider-unreachable") {
    // Reachability is the same fact for every address: it may honestly be
    // shown. Every answered request — refusal included — keeps the uniform
    // ok, so the response never reveals whether an address is known.
    return errorResponse(503, "service_unavailable", getDictionary("en").signInRoute.providerUnavailable);
  }
  return okResponse({ ok: true });
}
