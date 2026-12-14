/**
 * The shells' gate: who gets in, decided on the server.
 *
 * Three states look alike and must not be confused (WO-08's contract):
 * no session is a redirect to sign-in; a session the API answers 403 for
 * is the no-access page; an API that could not be reached is the
 * cannot-reach page — never "no access" for a service that was never
 * asked. The call itself goes through the same bridge machinery the
 * browser uses, with the session the server holds.
 */

import { bridgeRequest } from "@/lib/api/bridge";
import { ApiError, ApiOfflineError, toApiError } from "@/lib/api/errors";
import { SupabaseSettingsError } from "@/lib/utils/settings";
import type { SupabaseCookieAdapter } from "@/lib/supabase/client";
import { readSession, SessionUnverifiableError } from "./session";

/** What a shell does with the visitor in front of it. */
export type ShellDecision =
  | { kind: "redirect"; to: string }
  | { kind: "no-access" }
  | { kind: "forbidden" }
  | { kind: "wrong-shell" }
  | { kind: "unreachable" }
  | { kind: "member" };

/** Which side of the portal a shell is for (the backend's `me` kinds). */
export type ShellAudience = "org_member" | "project_member";

/**
 * Decide whether this visitor enters this shell.
 *
 * The three honest states stay distinct: no session redirects; a session
 * without membership is no-access; a member of the other kind — a client
 * on the admin side, an internal user on the client side — is told this
 * is the wrong part of the portal, not that they have no membership; an
 * API that could not be reached is the cannot-reach page.
 *
 * @param adapter - The request's cookie adapter (read-only is fine: the
 *   gate writes no cookies).
 * @param input - `audience` is the kind this shell admits;
 *   `signInPath` redirects here without a session; `fetch` replaces both
 *   transports (tests).
 * @returns The decision the layout renders.
 */
export async function gateShell(
  adapter: SupabaseCookieAdapter,
  input: { audience: ShellAudience; signInPath: string; fetch?: typeof globalThis.fetch },
): Promise<ShellDecision> {
  let session: { accessToken: string } | null;
  try {
    session = await readSession(adapter, { fetch: input.fetch });
  } catch (error) {
    // A misconfigured deployment or a key-set outage is "cannot reach the
    // service", never a redirect to sign-in for a visitor who is signed in.
    if (error instanceof SupabaseSettingsError || error instanceof SessionUnverifiableError) {
      return { kind: "unreachable" };
    }
    throw error;
  }
  if (session === null) {
    return { kind: "redirect", to: input.signInPath };
  }
  try {
    const response = await bridgeRequest(
      {
        method: "GET",
        segments: ["v1", "auth", "me"],
        rawPathname: "/api/v1/auth/me",
        search: "",
        headers: new Headers(),
        body: null,
      },
      { adapter, fetch: input.fetch },
    );
    if (response.ok) {
      const me = (await response.json()) as { kind?: unknown };
      if (me.kind === input.audience) return { kind: "member" };
      // Only the one known other kind is the wrong shell. An answer we do
      // not understand is not a decision about the visitor: unreachable.
      const otherKind: ShellAudience = input.audience === "org_member" ? "project_member" : "org_member";
      if (me.kind === otherKind) return { kind: "wrong-shell" };
      return { kind: "unreachable" };
    }
    throw await toApiError(response);
  } catch (error) {
    if (error instanceof ApiOfflineError) return { kind: "unreachable" };
    if (error instanceof ApiError) {
      if (error.status === 403) {
        // Two different 403s: no membership at all, or a member the
        // portal cannot place. They get different pages, because telling
        // an active member they have no membership is a lie.
        return error.code === "not_a_member" ? { kind: "no-access" } : { kind: "forbidden" };
      }
      if (error.status === 401) return { kind: "redirect", to: input.signInPath };
      return { kind: "unreachable" };
    }
    return { kind: "unreachable" };
  }
}
