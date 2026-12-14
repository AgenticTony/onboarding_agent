/**
 * `apiFetch()`: the one way the browser calls the API.
 *
 * Everything goes through the same-origin bridge (`/api/...`), so no token
 * is ever readable by page scripts and the API needs no cross-origin
 * configuration. This helper never sends a request id — the backend
 * generates its own and ignores inbound ones by design — and it reads the
 * response's `X-Request-Id`, attaching it to every typed error so the
 * message a user sees quotes it.
 *
 * The response comes back unbuffered: a caller that needs a stream reads
 * `response.body`; a caller that wants JSON uses `apiFetchJson`. Nothing
 * here reads the body before the caller does.
 */

import { ApiOfflineError, toApiError } from "./errors";

/** Injection points for tests: the transport, nothing else. */
export interface ApiFetchOptions {
  fetch?: typeof globalThis.fetch;
}

/**
 * Call the API through the bridge.
 *
 * @param path - The path after the mount: `/v1/auth/me`, not `/api/...`.
 * @param init - Standard fetch init; the method, body and headers cross.
 *   A `content-type` default is applied only to a string body — anything
 *   else (`FormData`, `Blob`, `URLSearchParams`) is left to the browser,
 *   which sets the type and the multipart boundary itself.
 * @param options - `fetch` replaces the transport (tests).
 * @returns The ok response, body unread.
 * @throws ApiError for every non-ok answer, mapped from the one error
 *   shape; ApiOfflineError when the bridge could not be reached.
 */
export async function apiFetch(path: string, init: RequestInit = {}, options: ApiFetchOptions = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  if (!headers.has("accept")) headers.set("accept", "application/json");
  if (typeof init.body === "string" && !headers.has("content-type")) {
    headers.set("content-type", "application/json");
  }
  const transport = options.fetch ?? globalThis.fetch;
  let response: Response;
  try {
    response = await transport(`/api${path}`, {
      ...init,
      headers,
      credentials: "same-origin",
    });
  } catch (error) {
    // A request the caller aborted is the caller's outcome, not an
    // offline error: the stream's consumer cancelled it on purpose.
    if (init.signal?.aborted) throw error;
    throw new ApiOfflineError();
  }
  if (!response.ok) {
    throw await toApiError(response);
  }
  return response;
}

/**
 * Call the API and parse the answer as JSON.
 *
 * @param path - The path after the mount.
 * @param init - Standard fetch init.
 * @param options - `fetch` replaces the transport (tests).
 * @returns The parsed body.
 * @throws ApiError for every non-ok answer; ApiOfflineError when the
 *   bridge could not be reached.
 */
export async function apiFetchJson<T>(path: string, init: RequestInit = {}, options: ApiFetchOptions = {}): Promise<T> {
  const response = await apiFetch(path, init, options);
  return (await response.json()) as T;
}
