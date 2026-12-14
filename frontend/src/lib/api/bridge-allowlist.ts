/**
 * The bridge's path-and-method allowlist: data, nothing else.
 *
 * An unknown path or method is a 404 before any upstream request, so the
 * bridge is never an open proxy. Adding a route for a later work order is
 * one line here — `":id"` matches exactly one segment.
 *
 * The paths are what follows the `/api` mount in the browser, which is
 * also what the backend serves (its routers carry the `/api/v1/...`
 * prefixes themselves).
 */

/** One allowed route: a method and its path segments. */
export interface BridgeAllowlistEntry {
  method: string;
  segments: readonly (string | ":id")[];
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
 * Does the allowlist admit this method and these validated segments?
 *
 * @param method - The HTTP method, upper case.
 * @param segments - The already-validated path segments (no empty, dot,
 *   traversal or separator content).
 * @returns True when an entry matches exactly.
 */
export function allowlistMatches(method: string, segments: readonly string[]): boolean {
  return BRIDGE_ALLOWLIST.some(
    (entry) =>
      entry.method === method &&
      entry.segments.length === segments.length &&
      entry.segments.every((expected, index) =>
        expected === ":id"
          ? ID_SEGMENT.test(segments[index] ?? "")
          : expected === segments[index],
      ),
  );
}
