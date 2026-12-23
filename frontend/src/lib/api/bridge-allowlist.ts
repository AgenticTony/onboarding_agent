/**
 * The bridge's path-and-method allowlist: data, nothing else.
 *
 * An unknown path or method is a 404 before any upstream request, so the
 * bridge is never an open proxy. Adding a route for a later work order is
 * one line here — `":id"` matches exactly one segment.
 *
 * Exactly one entry may carry `anonymous: true` (WO-10): a route the
 * invitation page must reach before any sign-in exists — the preview.
 * Every other entry keeps requiring a session, and the tests that pin
 * that stay green. The address route is deliberately absent from this
 * table: it is called server to server by the sign-in route, never
 * through the browser bridge, so the invited address never reaches a
 * browser.
 *
 * The paths are what follows the `/api` mount in the browser, which is
 * also what the backend serves (its routers carry the `/api/v1/...`
 * prefixes themselves).
 */

/** One allowed route: a method, its path segments, and its session rule. */
export interface BridgeAllowlistEntry {
  method: string;
  segments: readonly (string | ":id")[];
  /**
   * Present, and true, on the one route a caller without a session may
   * reach (WO-10: the invitation preview, which happens before sign-in).
   * Absent on every other entry: those refuse a caller without a session
   * before any upstream request.
   */
  anonymous?: true;
}

/** The backend surface the bridge forwards today. */
export const BRIDGE_ALLOWLIST: readonly BridgeAllowlistEntry[] = [
  { method: "GET", segments: ["v1", "auth", "me"] },
  { method: "GET", segments: ["v1", "organisation"] },
  { method: "GET", segments: ["v1", "projects"] },
  { method: "GET", segments: ["v1", "projects", ":id"] },
  { method: "GET", segments: ["v1", "admin", "projects"] },
  { method: "POST", segments: ["v1", "admin", "projects"] },
  { method: "GET", segments: ["v1", "admin", "projects", ":id"] },
  { method: "PATCH", segments: ["v1", "admin", "projects", ":id"] },
  { method: "GET", segments: ["v1", "admin", "clients"] },
  { method: "POST", segments: ["v1", "admin", "clients"] },
  { method: "GET", segments: ["v1", "admin", "projects", ":id", "invitations"] },
  { method: "POST", segments: ["v1", "admin", "projects", ":id", "invitations"] },
  { method: "POST", segments: ["v1", "admin", "projects", ":id", "invitations", ":id", "revoke"] },
  // WO-10: the invitation page's own calls. The preview is the one
  // anonymous route; accept and consents need the session the sign-in
  // writes. The address route stays out of this table on purpose.
  { method: "POST", segments: ["v1", "invitations", "preview"], anonymous: true },
  { method: "POST", segments: ["v1", "invitations", "accept"] },
  { method: "POST", segments: ["v1", "consents"] },
];

/** A `:id` segment: one value, no separators, no escapes. */
const ID_SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._~-]*$/;

/**
 * The response headers that pass through from the backend, as data beside
 * the routes: a later work order whose scope already reaches this file
 * adds its header here, in one line.
 *
 * `set-cookie` and `location` are deliberately absent and must stay so:
 * the backend sets no cookies (the session lives on this server), and a
 * `Location` from upstream would let a backend answer redirect the
 * browser somewhere this origin never chose.
 */
export const BRIDGE_PASSTHROUGH_RESPONSE_HEADERS: readonly string[] = [
  "content-type",
  "cache-control",
  "retry-after",
  "etag",
  "last-modified",
  "x-request-id",
  "content-disposition",
  "www-authenticate",
];

/**
 * The allowlist entry that admits this method and these validated
 * segments, or null when none does.
 *
 * @param method - The HTTP method, upper case.
 * @param segments - The already-validated path segments (no empty, dot,
 *   traversal or separator content).
 * @returns The matching entry, with its session rule, or null.
 */
export function allowlistEntryFor(
  method: string,
  segments: readonly string[],
): BridgeAllowlistEntry | null {
  return (
    BRIDGE_ALLOWLIST.find(
      (entry) =>
        entry.method === method &&
        entry.segments.length === segments.length &&
        entry.segments.every((expected, index) =>
          expected === ":id"
            ? ID_SEGMENT.test(segments[index] ?? "")
            : expected === segments[index],
        ),
    ) ?? null
  );
}

/**
 * Does the allowlist admit this method and these validated segments?
 *
 * @param method - The HTTP method, upper case.
 * @param segments - The already-validated path segments (no empty, dot,
 *   traversal or separator content).
 * @returns True when an entry matches exactly.
 */
export function allowlistMatches(method: string, segments: readonly string[]): boolean {
  return allowlistEntryFor(method, segments) !== null;
}
