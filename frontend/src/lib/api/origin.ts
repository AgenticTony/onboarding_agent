/**
 * The origin check every state-changing route runs.
 *
 * OWASP's Cross-Site Request Forgery Prevention cheat sheet: identify the
 * source origin from the `Origin` header (a forbidden header — scripts
 * cannot forge it), know the target origin from configuration ("the most
 * secure approach, as it's defined server-side"), and reject when they
 * differ. Missing headers and `Origin: null` are *not* evidence of a
 * same-origin request, so they are refused. The `Host` header is never
 * consulted: behind a proxy it names the proxy, and a forged `Host` must
 * not mint an accepted origin.
 *
 * The double-submit token WO-27 adds will layer on top of this; it does
 * not replace it.
 */

import { deploymentOrigin, type Env } from "@/lib/utils/settings";

/**
 * Does this method change state, and therefore need the origin check?
 *
 * @param method - The HTTP method, any case.
 * @returns True for everything a same-site script may only do from the
 *   application's own pages.
 */
export function isStateChanging(method: string): boolean {
  return !["GET", "HEAD", "OPTIONS"].includes(method.toUpperCase());
}

/**
 * Check one request's origin.
 *
 * @param method - The request's HTTP method.
 * @param headers - The request's headers.
 * @param env - The environment to read the deployment origin from; the
 *   process environment by default.
 * @returns True when the request may proceed. A POST with nothing
 *   configured fails closed: no origin, no state change. A malformed
 *   `PORTAL_APP_ORIGIN` fails closed too — loudly, with an error log
 *   naming the setting, never a quiet fall-back to the platform
 *   variables that would refuse every POST from the real domain.
 */
export function checkOrigin(method: string, headers: Headers, env: Env = process.env): boolean {
  if (!isStateChanging(method)) return true;
  let expected: string | null;
  try {
    expected = deploymentOrigin(env);
  } catch (error) {
    console.error((error instanceof Error ? error.message : String(error))); // i18n-ok: operator error log naming the setting, never rendered
    return false;
  }
  if (expected === null) return false;
  const origin = headers.get("origin");
  if (origin === null || origin === "null") return false;
  return normaliseOrigin(origin) === normaliseOrigin(expected);
}

/** Compare origins exactly, modulo a trailing slash. */
function normaliseOrigin(origin: string): string {
  return origin.endsWith("/") ? origin.slice(0, -1) : origin;
}

export { deploymentOrigin };
