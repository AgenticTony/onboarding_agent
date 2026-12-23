/**
 * Shared fakes and the in-process application for the WO-10 contract
 * tests.
 *
 * Not a test file: `tests/run.ts` only globs `*.test.ts`, and each
 * criterion's check runs one test file alone, so nothing here may carry
 * state another file must set up first.
 *
 * The application under test is the real one, wired together in process:
 * the page's own calls (what a browser would send to `/api/...`) are
 * answered by the real bridge and the real sign-in route cores, which in
 * turn call a recorded backend and a recorded provider. Nothing opens a
 * socket. The cookie store is one jar for the whole journey, the way a
 * browser's is: a session the verify route writes is the session the
 * next bridged call carries.
 *
 * Every address, token and project id here is invented.
 */

import { act } from "react";

import {
  SUPABASE_URL,
  makeCookieStore,
  recordedFetch,
  jsonResponse,
  withJwks,
  sessionJson,
  setSupabaseEnv,
  signedAccessToken,
  type FetchCall,
} from "./wo08_helpers";
import {
  renderUi,
  click,
  setInputValue,
  submitForm,
  axeSeriousAndCritical,
  buttonByText,
  afterDialogClose,
  type Ui,
} from "./wo09_helpers";

export {
  renderUi,
  click,
  setInputValue,
  submitForm,
  axeSeriousAndCritical,
  buttonByText,
  afterDialogClose,
  jsonResponse,
  recordedFetch,
  makeCookieStore,
  SUPABASE_URL,
  type FetchCall,
  type Ui,
};

/**
 * The server cores run in this process beside a rendered page, so the
 * provider's library finds a `window`, takes itself for a browser tab and
 * opens a `BroadcastChannel` per client. A server never does. Each open
 * channel keeps the process alive after the last test, so the channel is
 * taken away for the whole test file.
 */
Reflect.deleteProperty(globalThis, "BroadcastChannel");

/** Where the application pretends to be served, and where its backend is. */
export const APP_ORIGIN = "https://app.test";
export const BACKEND_ORIGIN = "https://backend.test";

/** The invitation link's token: 43 URL-safe characters, invented. */
export const TOKEN = "tOkEnSeCrEt00000000000000000000000000000000";
/** A token of the right length whose bytes match no invitation. */
export const UNKNOWN_TOKEN = "ZzZzZzZzZzZzZzZzZzZzZzZzZzZzZzZzZzZzZzZzZzZ";

/** The project the invitation opens, and what the preview answers for it. */
export const PROJECT_ID = "22222222-2222-4222-8222-222222222222";
export const PROJECT_TITLE = "Warehouse reporting";
export const ORGANISATION_NAME = "Northwind Traders";

/** The invited address (never shown whole) and its masked form. */
export const INVITED_EMAIL = "buyer@northwind.test";
export const MASKED_EMAIL = "b***@northwind.test";

/** The preview's four fields, exactly as the backend answers them. */
export interface Preview {
  project_title: string;
  organisation_name: string;
  masked_email: string;
  status: "valid" | "expired" | "revoked" | "used";
}

/** A preview for the one invitation, in the state asked for. */
export function aPreview(status: Preview["status"] = "valid"): Preview {
  return {
    project_title: PROJECT_TITLE,
    organisation_name: ORGANISATION_NAME,
    masked_email: MASKED_EMAIL,
    status,
  };
}

/** One recorded call, its body parsed when it was JSON. */
export interface RecordedCall {
  path: string;
  method: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

/** The backend's one error shape, as a JSON response. */
export function backendError(
  status: number,
  code: string,
  message = "refused by the fake backend",
  retryAfter?: number,
): Response {
  return jsonResponse(
    status,
    { error: { code, message }, request_id: "req-backend-1" },
    {
      "X-Request-Id": "req-backend-1",
      ...(retryAfter === undefined ? {} : { "Retry-After": String(retryAfter) }),
    },
  );
}

/** A provider refusal, in the shape the provider answers with. */
export function providerError(status: number, code: string, msg = "refused by the fake provider"): Response {
  return jsonResponse(status, { code, error_code: code, msg });
}

/**
 * The provider's refusal of a second code inside the resend window. Code
 * and words are the Auth server's own (`validateSentWithinFrequencyLimit`
 * and `generateFrequencyLimitErrorMessage` in github.com/supabase/auth).
 */
export function resendTooSoon(seconds: number): Response {
  return providerError(
    429,
    "over_email_send_rate_limit",
    `For security purposes, you can only request this after ${seconds} seconds.`,
  );
}

/** A browser that cannot reach the application at all. */
export const offlineFetch = (async (): Promise<Response> => {
  throw new TypeError("Failed to fetch");
}) as unknown as typeof globalThis.fetch;

/** What the backend answers, one responder per route. */
export interface BackendSetup {
  /** `POST /api/v1/invitations/preview`; the valid preview by default. */
  preview?: (body: Record<string, unknown>, headers: Headers) => Response | Promise<Response> | Record<string, unknown>;
  /** `POST /api/v1/invitations/address`; the invited address by default. */
  address?: (body: Record<string, unknown>, headers: Headers) => Response | Record<string, unknown>;
  /** `POST /api/v1/invitations/accept`; the project by default. */
  accept?: (body: Record<string, unknown>, headers: Headers) => Response | Record<string, unknown>;
  /** `POST /api/v1/consents`; a recorded consent (201) by default. */
  consent?: (body: Record<string, unknown>, headers: Headers) => Response | Record<string, unknown>;
  /** `GET /api/v1/projects`; the one project by default. */
  projects?: (headers: Headers) => Response | Record<string, unknown>;
  /** `GET /api/v1/projects/{id}`; the one project by default. */
  project?: (path: string, headers: Headers) => Response | Record<string, unknown>;
}

/** What the provider answers, one responder per call. */
export interface ProviderSetup {
  /** `POST /auth/v1/otp`: an accepted code request (`{}`) by default. */
  otp?: (body: Record<string, unknown>) => Response;
  /** `POST /auth/v1/verify`: a session by default. */
  verify?: (body: Record<string, unknown>) => Response;
}

/** The settings the application reads, as a test leaves them. */
export interface EnvSnapshot {
  restore: () => void;
}

const ENV_KEYS = [
  "PORTAL_SUPABASE_URL",
  "PORTAL_SUPABASE_PUBLISHABLE_KEY",
  "PORTAL_API_BASE_URL",
  "PORTAL_APP_ORIGIN",
  "PORTAL_BRIDGE_SECRET",
] as const;

/**
 * Set the application's server-side settings for one test and return the
 * way to put the process environment back.
 *
 * @param secret - The bridge secret to configure, or none.
 * @returns The restore function, for a `finally`.
 */
export function setAppEnv(secret?: string): EnvSnapshot {
  const saved = new Map<string, string | undefined>();
  for (const key of ENV_KEYS) saved.set(key, process.env[key]);
  setSupabaseEnv();
  process.env.PORTAL_API_BASE_URL = BACKEND_ORIGIN;
  process.env.PORTAL_APP_ORIGIN = APP_ORIGIN;
  if (secret === undefined) delete process.env.PORTAL_BRIDGE_SECRET;
  else process.env.PORTAL_BRIDGE_SECRET = secret;
  return {
    restore: () => {
      for (const [key, value] of saved) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    },
  };
}

/** Read a request body: a string, a stream, or nothing. */
async function bodyText(body: BodyInit | null | undefined): Promise<string> {
  if (body === null || body === undefined) return "";
  if (typeof body === "string") return body;
  return new Response(body).text();
}

/** Parse a JSON text; an empty body is `undefined`, anything else stays text. */
function parseBody(text: string): unknown {
  if (text === "") return undefined;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

/** How many of the page's calls have not been answered yet. */
let inFlight = 0;

/**
 * A responder's answer as a `Response`: a plain object takes the
 * fallback's status, and no answer at all is the fallback itself.
 */
async function asResponse(
  pending: Response | Promise<Response> | Record<string, unknown> | undefined,
  fallback: Response,
): Promise<Response> {
  const answer = await pending;
  if (answer instanceof Response) return answer;
  if (answer === undefined) return fallback;
  return jsonResponse(fallback.status, answer);
}

/** The application wired together in process. */
export interface TestApp {
  /** The transport the page is given: the browser's own calls. */
  fetch: typeof globalThis.fetch;
  /** The transport the application's server is given: backend and provider. */
  upstream: typeof globalThis.fetch;
  /** Every call the page made to the application's origin. */
  browserCalls: RecordedCall[];
  /** Every call the application's server made, to the backend or the provider, in order. */
  upstreamCalls: RecordedCall[];
  /** Every call the application's server made to the backend. */
  backendCalls: RecordedCall[];
  /** Every call the application's server made to the provider. */
  providerCalls: RecordedCall[];
  /** The one cookie jar behind the whole journey. */
  store: ReturnType<typeof makeCookieStore>;
  /** Put the process environment back. */
  restore: () => void;
}

/**
 * Wire the real bridge and the real sign-in route cores to recorded
 * backend and provider transports.
 *
 * @param setup - What the backend and the provider answer; sensible
 *   defaults stand in for every route a test does not override.
 * @param initialCookies - Cookies the browser already holds.
 * @returns The handles a test drives and inspects.
 */
export function createApp(
  setup: { backend?: BackendSetup; provider?: ProviderSetup; secret?: string } = {},
  initialCookies: Record<string, string> = {},
): TestApp {
  const env = setAppEnv(setup.secret);
  const store = makeCookieStore(initialCookies);
  // One page at a time: a call an earlier page left unanswered is not this one's.
  inFlight = 0;
  const browserCalls: RecordedCall[] = [];
  const upstreamCalls: RecordedCall[] = [];
  const backendCalls: RecordedCall[] = [];
  const providerCalls: RecordedCall[] = [];
  const backend = setup.backend ?? {};
  const provider = setup.provider ?? {};

  const upstream = recordedFetch(
    withJwks(async (url: URL, init: RequestInit): Promise<Response> => {
      const method = (init.method ?? "GET").toUpperCase();
      const headers = new Headers(init.headers);
      const call: RecordedCall = {
        path: url.pathname,
        method,
        query: url.searchParams,
        headers,
        body: parseBody(await bodyText(init.body)),
      };
      upstreamCalls.push(call);
      const body = (call.body ?? {}) as Record<string, unknown>;
      if (url.origin === BACKEND_ORIGIN) {
        backendCalls.push(call);
        if (method === "POST" && url.pathname === "/api/v1/invitations/preview") {
          return asResponse(backend.preview?.(body, headers), jsonResponse(200, aPreview()));
        }
        if (method === "POST" && url.pathname === "/api/v1/invitations/address") {
          return asResponse(backend.address?.(body, headers), jsonResponse(200, { email: INVITED_EMAIL }));
        }
        if (method === "POST" && url.pathname === "/api/v1/invitations/accept") {
          return asResponse(backend.accept?.(body, headers), jsonResponse(200, { project_id: PROJECT_ID }));
        }
        if (method === "POST" && url.pathname === "/api/v1/consents") {
          // The consent route answers 201 for the first recording.
          return asResponse(
            backend.consent?.(body, headers),
            jsonResponse(201, {
              id: "c3333333-3333-4333-8333-333333333333",
              project_id: PROJECT_ID,
              user_id: "11111111-1111-4111-8111-111111111111",
              notice_version: 1,
              created_at: "2026-12-17T10:00:00Z",
            }),
          );
        }
        if (method === "GET" && url.pathname === "/api/v1/projects") {
          return asResponse(
            backend.projects?.(headers),
            jsonResponse(200, [{ id: PROJECT_ID, title: PROJECT_TITLE, status: "in_progress" }]),
          );
        }
        if (method === "GET" && /^\/api\/v1\/projects\/[^/]+$/.test(url.pathname)) {
          return asResponse(
            backend.project?.(url.pathname, headers),
            jsonResponse(200, { id: PROJECT_ID, title: PROJECT_TITLE, status: "in_progress" }),
          );
        }
        return backendError(404, "not_found", "No such route.");
      }
      if (url.origin === SUPABASE_URL) {
        providerCalls.push(call);
        if (method === "POST" && url.pathname === "/auth/v1/otp") {
          return provider.otp?.(body) ?? jsonResponse(200, {});
        }
        if (method === "POST" && url.pathname === "/auth/v1/verify") {
          return (
            provider.verify?.(body) ??
            jsonResponse(200, sessionJson({ accessToken: await signedAccessToken() }))
          );
        }
        throw new Error(`unexpected provider call in test: ${method} ${url.pathname}`); // i18n-ok: developer-facing harness error, never rendered
      }
      throw new Error(`unexpected origin in test: ${url.origin}`); // i18n-ok: developer-facing harness error, never rendered
    }),
  );

  const app = recordedFetch(async (url: URL, init: RequestInit): Promise<Response> => {
    const method = (init.method ?? "GET").toUpperCase();
    const headers = new Headers(init.headers);
    // A browser adds `Origin` to every state-changing request itself.
    if (method !== "GET" && !headers.has("origin")) headers.set("origin", APP_ORIGIN);
    const text = await bodyText(init.body);
    browserCalls.push({
      path: url.pathname,
      method,
      query: url.searchParams,
      headers,
      body: parseBody(text),
    });
    if (url.pathname.startsWith("/api/v1/")) {
      const { bridgeRequest } = await import("../src/lib/api/bridge");
      return bridgeRequest(
        {
          method,
          segments: url.pathname.slice("/api/".length).split("/"),
          rawPathname: url.pathname,
          search: url.search,
          headers,
          body: text === "" ? null : new Response(text).body,
        },
        { adapter: store.adapter, fetch: upstream.fetch },
      );
    }
    if (url.pathname === "/api/auth/invitation-code" || url.pathname === "/api/auth/invitation-verify") {
      const { handleInvitationCodeRoute, handleInvitationVerifyRoute } = await import(
        "../src/lib/auth/invitation-sign-in"
      );
      const input = { origin: headers.get("origin"), body: parseBody(text), headers, fetch: upstream.fetch };
      return url.pathname === "/api/auth/invitation-code"
        ? handleInvitationCodeRoute(store.adapter, input)
        : handleInvitationVerifyRoute(store.adapter, input);
    }
    throw new Error(`unexpected application call in test: ${method} ${url.pathname}`); // i18n-ok: developer-facing harness error, never rendered
  });

  return {
    fetch: counted(app.fetch),
    upstream: upstream.fetch,
    browserCalls,
    upstreamCalls,
    backendCalls,
    providerCalls,
    store,
    restore: env.restore,
  };
}

/** Count one page call while it is unanswered. */
function counted(fetch: typeof globalThis.fetch): typeof globalThis.fetch {
  return (async (...args: Parameters<typeof fetch>) => {
    inFlight += 1;
    try {
      return await fetch(...args);
    } finally {
      inFlight -= 1;
    }
  }) as typeof globalThis.fetch;
}

/**
 * Let the page finish what it started: every call answered, and every
 * promise and effect after it landed. A journey is several calls long and
 * each does real work (a signature, a verifier), so one turn of the event
 * loop is not enough. Never call this in a state whose call never answers.
 */
export async function settle(): Promise<void> {
  await act(async () => {
    const deadline = performance.now() + 5_000;
    for (let quiet = 0; quiet < 5; quiet = inFlight === 0 ? quiet + 1 : 0) {
      if (performance.now() > deadline) throw new Error("the page never came to rest"); // i18n-ok: developer-facing harness error, never rendered
      await new Promise((resolve) => setImmediate(resolve));
    }
  });
}

/** The calls among `calls` that went to one path. */
export function callsTo(calls: RecordedCall[], path: string): RecordedCall[] {
  return calls.filter((call) => call.path === path);
}

/** The methods of `calls`, in order. */
export function methodsOf(calls: RecordedCall[]): string[] {
  return calls.map((call) => call.method);
}

/** Every control in the document with no programmatically associated name. */
export function unlabelledControls(dom: Document): string[] {
  const unlabelled: string[] = [];
  for (const control of dom.querySelectorAll("input, select, textarea, [role='combobox']")) {
    const element = control as HTMLInputElement | HTMLButtonElement | HTMLSelectElement | HTMLTextAreaElement;
    if (element.getAttribute("aria-hidden") === "true") continue;
    const name = element.getAttribute("name") ?? element.getAttribute("aria-label") ?? "";
    const labelledBy = element.getAttribute("aria-labelledby");
    const hasLabel = element.labels !== null && element.labels.length > 0;
    const hasLabelledBy = labelledBy !== null && labelledBy.split(/\s+/).every((id) => dom.getElementById(id) !== null);
    if (!hasLabel && !hasLabelledBy && element.getAttribute("aria-label") === null) {
      unlabelled.push(`${element.tagName.toLowerCase()}[${name}]`);
    }
  }
  for (const button of dom.querySelectorAll("button")) {
    const text = (button.textContent ?? "").trim();
    const aria = button.getAttribute("aria-label") ?? button.getAttribute("aria-labelledby");
    if (text === "" && aria === null) unlabelled.push("button[unnamed]");
  }
  return unlabelled;
}

/** A page's text, tags stripped and whitespace collapsed. */
export function pageText(dom: Document): string {
  return (dom.body.textContent ?? "").replace(/\s+/g, " ");
}

/** Is `element` the document's focused element? */
export function hasFocus(ui: Ui, element: Element | null): boolean {
  return element !== null && ui.dom.window.document.activeElement === element;
}

/**
 * Load one application module inside a test, so a criterion that is not
 * built yet fails its own test with a message naming what is missing —
 * never the whole file at load.
 *
 * @param path - The module to load.
 * @param what - What the criterion calls it, for the failure message.
 * @returns The loaded module.
 */
export async function load<T>(path: string, what: string): Promise<T> {
  try {
    return (await import(path)) as T;
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    throw new Error(`${what} does not exist yet (${path}): ${reason}`); // i18n-ok: developer-facing test failure, never rendered
  }
}
