/**
 * The bridge: same-origin `/api` calls forwarded to the backend with the
 * session the server holds.
 *
 * The browser talks to one origin and holds no token it can read. What
 * this module must never be is an open proxy: the upstream URL is built
 * from the setting and the normalised path only; `..`, encoded dots,
 * encoded or double slashes, backslashes and absolute URLs answer 404
 * before any upstream request; the allowlist fails closed; and the
 * inbound `Host`, `Cookie`, `Authorization` and every `X-Portal-*` header
 * never cross.
 *
 * The response body is never read into memory: the upstream stream is the
 * response body, so server-sent events reach the browser as they happen,
 * and a disconnect cancels the upstream request.
 */

import { getDictionary } from "@/i18n";
import { errorResponse, newRequestId } from "./errors";
import { checkOrigin } from "./origin";
import { allowlistEntryFor, BRIDGE_PASSTHROUGH_RESPONSE_HEADERS } from "./bridge-allowlist";
import { readSession, SessionUnverifiableError } from "@/lib/auth/session";
import type { SupabaseCookieAdapter } from "@/lib/supabase/client";
import { apiBaseUrl, bridgeSecret, SupabaseSettingsError, type Env } from "@/lib/utils/settings";

/** One inbound call, as the route handler sees it. */
export interface BridgeCall {
  method: string;
  /** The catch-all segments as Next decoded them. */
  segments: readonly string[];
  /** The raw pathname, still encoded, starting `/api/`. */
  rawPathname: string;
  /** The query string, with its leading `?` or empty. */
  search: string;
  headers: Headers;
  body: ReadableStream<Uint8Array> | null;
  /** Aborted when the caller disconnects. */
  signal?: AbortSignal;
}

/** What the bridge needs from its environment. */
export interface BridgeDeps {
  adapter: SupabaseCookieAdapter;
  fetch?: typeof globalThis.fetch;
  env?: Env;
}

/**
 * Serve one `/api` call.
 *
 * @param call - The inbound request.
 * @param deps - The session adapter, the transport (tests) and the
 *   environment.
 * @returns The response for the browser: the backend's status, headers and
 *   streaming body, or a refusal in the backend's own error shape.
 */
export async function bridgeRequest(call: BridgeCall, deps: BridgeDeps): Promise<Response> {
  const copy = getDictionary("en").bridge;

  // 1. The path is validated in both forms before anything is built from it,
  //    and the allowlist fails closed: an unknown route is not proxied,
  //    whatever its origin — 404, never an upstream request.
  const method = call.method.toUpperCase();
  const segments = normaliseSegments(call.segments, call.rawPathname);
  if (segments === null) {
    return errorResponse(404, "not_found", copy.notFound);
  }
  const entry = allowlistEntryFor(method, segments);
  if (entry === null) {
    return errorResponse(404, "not_found", copy.notFound);
  }

  // 2. The origin check guards every state-changing route that exists.
  if (!checkOrigin(call.method, call.headers, deps.env)) {
    return errorResponse(403, "forbidden", copy.originRefused);
  }

  // 3. A caller without a session is refused here, without an upstream
  //    request; a session that cannot be used (expired, revoked, tampered)
  //    is the same 401, never a 500. A misconfigured deployment is a 503,
  //    not "no session": the caller is signed in, the service is broken.
  //    The one anonymous entry (WO-10: the invitation preview, which
  //    happens before any sign-in exists) skips the session read entirely
  //    — it attaches no token, and a broken session cookie cannot break it.
  let session: { accessToken: string } | null = null;
  if (entry.anonymous !== true) {
    try {
      session = await readSession(deps.adapter, { fetch: deps.fetch });
    } catch (error) {
      if (error instanceof SupabaseSettingsError || error instanceof SessionUnverifiableError) {
        // A deployment fault or a key-set outage: the caller may well be
        // signed in, so the answer is 503, never "no session".
        return errorResponse(503, "service_unavailable", copy.misconfigured);
      }
      throw error;
    }
    if (session === null) {
      return errorResponse(401, "unauthorized", copy.noSession);
    }
  }

  // 4. The upstream URL: the setting's base plus the normalised path. The
  //    inbound Host never shapes it.
  const upstreamUrl = new URL(`/api/${segments.join("/")}${call.search}`, apiBaseUrl(deps.env));

  const headers = new Headers();
  headers.set("accept", call.headers.get("accept") ?? "application/json");
  const contentType = call.headers.get("content-type");
  if (contentType !== null) headers.set("content-type", contentType);
  if (session !== null) {
    headers.set("authorization", `Bearer ${session.accessToken}`); // i18n-ok: HTTP authorization scheme token, not copy
  }

  // 5. The client address Vercel vouches for, and the secret that makes
  //    the backend believe it. `x-vercel-forwarded-for` is the copy a
  //    proxy on top of Vercel cannot overwrite; without the secret
  //    configured, neither header is sent and the backend rate-limits
  //    blind rather than trust a forgeable value.
  const secret = bridgeSecret(deps.env);
  if (secret !== null) {
    const address =
      call.headers.get("x-vercel-forwarded-for") ??
      call.headers.get("x-forwarded-for") ??
      call.headers.get("x-real-ip");
    if (address !== null) headers.set("x-portal-client-address", address);
    headers.set("x-portal-bridge-secret", secret);
  }

  // 6. Forward. The body streams; a caller's disconnect cancels upstream.
  const transport = deps.fetch ?? globalThis.fetch;
  let upstream: Response;
  try {
    upstream = await transport(upstreamUrl, {
      method,
      headers,
      body: call.body,
      ...(call.body !== null ? { duplex: "half" } : {}),
      redirect: "error",
      cache: "no-store",
      signal: call.signal,
    });
  } catch {
    return errorResponse(503, "service_unavailable", copy.unreachable);
  }

  // 7. Pass the answer through: status, the allowlisted headers, the
  //    stream itself. Nothing here buffers.
  const responseHeaders = new Headers();
  for (const name of BRIDGE_PASSTHROUGH_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) responseHeaders.set(name, value);
  }
  if (responseHeaders.get("x-request-id") === null) {
    responseHeaders.set("x-request-id", newRequestId());
  }
  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: responseHeaders,
  });
}

/**
 * Validate and normalise the catch-all segments.
 *
 * Both forms are checked — the segments as Next decoded them and the raw
 * still-encoded pathname — because each reveals a different smuggling
 * shape. Returns null when anything about the path is not a plain
 * allowlist-shaped path.
 */
function normaliseSegments(segments: readonly string[], rawPathname: string): string[] | null {
  if (!rawPathname.startsWith("/api/")) return null;
  // The raw form: no escapes, no empty segments, no dots-as-dots, no
  // colons — an absolute URL smuggled as the path carries one in its
  // scheme, and no allowlisted path segment ever does.
  const rawRest = rawPathname.slice("/api/".length);
  if (rawRest === "") return null;
  for (const rawSegment of rawRest.split("/")) {
    if (!/^[A-Za-z0-9._~!$&'()*+,;=@-]+$/.test(rawSegment)) return null;
    if (rawSegment === "." || rawSegment === "..") return null; // i18n-ok: path segment tokens, not copy
  }
  // The decoded form: the same rules after Next's decoding, plus no
  // separator smuggled inside a segment.
  if (segments.length === 0) return null;
  for (const segment of segments) {
    if (segment === "" || segment === "." || segment === "..") return null; // i18n-ok: path segment tokens, not copy
    if (!/^[A-Za-z0-9._~!$&'()*+,;=@-]+$/.test(segment)) return null;
  }
  return [...segments];
}
