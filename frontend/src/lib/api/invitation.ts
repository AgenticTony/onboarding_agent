/**
 * The invitation page's own calls, and the two constants its copy and
 * its rules hang on (WO-10). Client-safe: imported by the browser
 * components, so it may not import anything that touches a session.
 *
 * Every call goes through `apiFetch` — the one door from the browser —
 * and every path here is a constant. The address route is not among
 * them: it is called server to server by the sign-in route, never from
 * a page, so the invited address never reaches a browser.
 */

import { apiFetch, type ApiFetchOptions } from "./apiFetch";

/** The invitation token's exact shape: 43 URL-safe characters. */
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{43}$/;

/**
 * Is this value one invitation token, exactly?
 *
 * The page's address carries the token; a value that is not this shape
 * is no link anyone was sent, and the page asks the preview nothing.
 *
 * @param value - The path segment.
 * @returns True only for a well-formed token.
 */
export function isInvitationToken(value: string): boolean {
  return TOKEN_PATTERN.test(value);
}

/**
 * The notice version the page records consent against. One constant,
 * pinned to the backend's own `PRIVACY_NOTICE_VERSION` by a test that
 * reads it from `backend/app/api/v1/consents.py`, so the two cannot
 * drift: a consent must name the document its holder saw.
 */
export const PRIVACY_NOTICE_VERSION = 1;

/**
 * The provider's resend limit per user, in seconds: one code request a
 * minute, the documented default. The page's countdown starts from here
 * once a code was sent; a refused request carries the provider's own
 * number instead. Pinned by the sign-in tests.
 */
export const RESEND_WINDOW_SECONDS = 60;

/** What the preview answers: four fields, and nothing else. */
export interface InvitationPreview {
  project_title: string;
  organisation_name: string;
  masked_email: string;
  status: "valid" | "expired" | "revoked" | "used";
}

/** What an acceptance answers: the opened project, alone. */
export interface AcceptanceResponse {
  project_id: string;
}

/** Ask the preview what one link opens (the one anonymous route). */
export function fetchInvitationPreview(
  token: string,
  options: ApiFetchOptions = {},
): Promise<InvitationPreview> {
  return apiFetchJsonPath<InvitationPreview>("/v1/invitations/preview", token, options);
}

/** Ask the server to email the code for the invitation's address. */
export function requestInvitationCode(
  token: string,
  options: ApiFetchOptions = {},
): Promise<{ ok: true }> {
  return apiFetchJsonPath("/auth/invitation-code", token, options);
}

/** Offer the typed code with the token, for the server to verify. */
export function verifyInvitationCode(
  token: string,
  code: string,
  options: ApiFetchOptions = {},
): Promise<{ ok: true }> {
  return apiFetchJsonPath("/auth/invitation-verify", { token, code }, options);
}

/** Accept the invitation — once — and return the project it opened. */
export function acceptInvitation(
  token: string,
  options: ApiFetchOptions = {},
): Promise<AcceptanceResponse> {
  return apiFetchJsonPath("/v1/invitations/accept", token, options);
}

/** Record consent to the current notice, for the accepted project. */
export function recordConsent(
  projectId: string,
  options: ApiFetchOptions = {},
): Promise<Record<string, unknown>> {
  return postJson<Record<string, unknown>>(
    "/v1/consents",
    { project_id: projectId, notice_version: PRIVACY_NOTICE_VERSION },
    options,
  );
}

/** One JSON POST with a token-only or given body. */
function apiFetchJsonPath<T>(
  path: string,
  body: string | Record<string, string>,
  options: ApiFetchOptions,
): Promise<T> {
  const payload = typeof body === "string" ? { token: body } : body;
  return postJson<T>(path, payload, options);
}

/** One JSON POST through the one door from the browser. */
async function postJson<T>(
  path: string,
  body: Record<string, unknown>,
  options: ApiFetchOptions,
): Promise<T> {
  const response = await apiFetch(path, {
    method: "POST",
    body: JSON.stringify(body),
  }, options);
  return (await response.json()) as T;
}
