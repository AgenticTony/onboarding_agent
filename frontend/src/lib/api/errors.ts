/**
 * The one error mapping, shared by the browser helper and server-side
 * callers.
 *
 * The backend answers every error as
 * `{"error": {"code": ..., "message": ...}, "request_id": ...}`, and the
 * bridge answers its own refusals in that same shape, so the browser
 * parses exactly one shape. This module turns a `Response` into a typed
 * error carrying the backend's code and message and the response's
 * request id — never a stack trace, never a raw body.
 */

/** Copy keys for the messages a user sees (resolved from the dictionary). */
export type ApiCopyKey =
  | "unauthorized"
  | "forbidden"
  | "notFound"
  | "conflict"
  | "validation"
  | "rateLimited"
  | "offline"
  | "unavailable";

/**
 * One backend error, typed.
 *
 * `message` is the backend's own message — for logs and diagnosis. The
 * copy a user sees is looked up in the dictionary by `copyKey` and
 * interpolates the request id.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string;
  readonly retryAfter?: number;
  readonly copyKey: ApiCopyKey;

  constructor(input: {
    status: number;
    code: string;
    message: string;
    requestId: string;
    retryAfter?: number;
  }) {
    super(input.message);
    this.name = "ApiError"; // i18n-ok: exception class name, never rendered
    this.status = input.status;
    this.code = input.code;
    this.requestId = input.requestId;
    this.retryAfter = input.retryAfter;
    this.copyKey = copyKeyFor(input.status);
  }
}

/** The offline error's log message; the user sees dictionary copy. */
const OFFLINE_MESSAGE = "The backend could not be reached."; // i18n-ok: operator log message; the user sees dictionary copy

/** The backend could not be reached at all. */
export class ApiOfflineError extends ApiError {
  constructor() {
    super({
      status: 0,
      code: "offline",
      message: OFFLINE_MESSAGE,
      requestId: "",
    });
    this.name = "ApiOfflineError"; // i18n-ok: exception class name, never rendered
  }
}

/** Which dictionary copy belongs to a status. */
function copyKeyFor(status: number): ApiCopyKey {
  switch (status) {
    case 0:
      return "offline";
    case 401:
      return "unauthorized";
    case 403:
      return "forbidden";
    case 404:
      return "notFound";
    case 409:
      return "conflict";
    case 422:
      return "validation";
    case 429:
      return "rateLimited";
    default:
      return "unavailable";
  }
}

/** A fresh request id, for the bridge's own answers. */
export function newRequestId(): string {
  return crypto.randomUUID().replace(/-/g, "");
}

/** The one error shape, as a JSON string. */
export function errorShapeJson(code: string, message: string, requestId: string): string {
  return JSON.stringify({ error: { code, message }, request_id: requestId });
}

/**
 * Build a JSON error response in the backend's shape.
 *
 * @param status - The HTTP status to answer with.
 * @param code - The machine-readable code.
 * @param message - The message; static, dictionary-sourced, no secrets.
 * @param headers - Extra response headers (a `Retry-After`, for one);
 *   the request id is stamped on header and body regardless.
 * @returns The response, ready to return from a route.
 */
export function errorResponse(
  status: number,
  code: string,
  message: string,
  headers: Record<string, string> = {},
): Response {
  const requestId = newRequestId();
  return new Response(errorShapeJson(code, message, requestId), {
    status,
    headers: {
      "content-type": "application/json",
      "X-Request-Id": requestId,
      "cache-control": "no-store",
      ...headers,
    },
  });
}

/** A small JSON success response with the same no-store discipline. */
export function okResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

/** The shape every backend and bridge error body carries. */
interface BackendErrorBody {
  error?: { code?: unknown; message?: unknown };
  request_id?: unknown;
}

/**
 * Map one response to a typed error.
 *
 * The single mapping both sides use: `apiFetch()` in the browser and the
 * shells' server-side calls. A body that is not the expected shape still
 * becomes a typed error — the status is always trustworthy, the rest is
 * best-effort.
 *
 * @param response - The non-ok response.
 * @returns The typed error to throw.
 */
export async function toApiError(response: Response): Promise<ApiError> {
  let code = "http_error";
  let message = `The request failed with status ${response.status}.`; // i18n-ok: fallback log message; the user sees dictionary copy
  let requestId = response.headers.get("x-request-id") ?? "";
  try {
    const body = (await response.json()) as BackendErrorBody;
    if (typeof body.error?.code === "string") code = body.error.code;
    if (typeof body.error?.message === "string") message = body.error.message;
    if (typeof body.request_id === "string" && body.request_id !== "") requestId = body.request_id;
  } catch {
    // Not JSON: the status-derived defaults stand.
  }
  const retryAfterHeader = response.headers.get("retry-after");
  const retryAfter = retryAfterHeader !== null && /^\d+$/.test(retryAfterHeader) ? Number(retryAfterHeader) : undefined;
  return new ApiError({ status: response.status, code, message, requestId, retryAfter });
}

/**
 * The message a user sees for one error: dictionary copy, quoting the
 * request id so support can find the log line.
 *
 * @param copy - The dictionary's apiErrors section.
 * @param error - The typed error.
 * @returns The interpolated message.
 */
export function apiErrorMessage(
  copy: Record<ApiCopyKey, string>,
  error: ApiError,
): string {
  const template = copy[error.copyKey];
  const withId = error.requestId === "" ? template : template.replace("{requestId}", error.requestId);
  return withId;
}
