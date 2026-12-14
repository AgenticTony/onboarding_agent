/**
 * The core of `POST /auth/sign-out`, without the framework.
 *
 * The origin check runs before anything else, as on every state-changing
 * route; then the session is revoked and the cookies cleared whatever the
 * provider's answer was.
 */

import { getDictionary } from "@/i18n";
import { checkOrigin } from "@/lib/api/origin";
import { errorResponse, okResponse } from "@/lib/api/errors";
import type { SupabaseCookieAdapter } from "@/lib/supabase/client";
import { SupabaseSettingsError } from "@/lib/utils/settings";
import { signOut } from "./sign-out";

/**
 * Handle one sign-out request.
 *
 * @param adapter - The request's cookie adapter.
 * @param input - The inbound `Origin` header and `fetch` to replace the
 *   transport (tests).
 * @returns The JSON response; 403 in the one error shape on a refused
 *   origin, before any provider call.
 */
export async function handleSignOutRoute(
  adapter: SupabaseCookieAdapter,
  input: { origin: string | null; fetch?: typeof globalThis.fetch },
): Promise<Response> {
  if (!checkOrigin("POST", new Headers(input.origin === null ? {} : { origin: input.origin }))) {
    return errorResponse(403, "forbidden", getDictionary("en").signOutRoute.originRefused);
  }
  try {
    await signOut(adapter, { fetch: input.fetch });
  } catch (error) {
    // A misconfigured deployment answers in the one error shape, not a
    // non-JSON 500.
    if (error instanceof SupabaseSettingsError) {
      return errorResponse(503, "service_unavailable", getDictionary("en").signOutRoute.unavailable);
    }
    throw error;
  }
  return okResponse({ ok: true });
}
