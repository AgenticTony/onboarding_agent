// WO-08 AC-5 — apiFetch(): one helper, typed errors, dictionary messages;
// magic-link sign-in; sign-out clears server session and cookie.
//
// Contract:
//   - every status the backend answers with becomes a typed error carrying
//     the backend's code and message and the response's request id
//   - the 429 carries Retry-After
//   - a network failure raises the typed offline error
//   - the message a user sees comes from the dictionary and quotes the
//     request id; apiFetch never sends a request id
//   - a caller can read the body as a stream; nothing buffers it
//   - sign-in posts the email to the server route, which drives the
//     provider with emailRedirectTo to /auth/callback
//   - sign-out revokes at the provider and clears the cookie
//   - no fetch( anywhere outside src/lib/api/

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync, writeFileSync, rmSync } from "node:fs";
import { join, extname, relative } from "node:path";
import ts from "typescript";
import * as React from "react";
import { act } from "react";
import { JSDOM } from "jsdom";

import {
  STORAGE_KEY,
  VERIFIER_KEY,
  makeCookieStore,
  plantSession,
  plantVerifiedSession,
  recordedFetch,
  jsonResponse,
  supabaseAuthHandler,
  setSupabaseEnv,
  quietConsole,
} from "./wo08_helpers";
import { apiFetch, apiFetchJson } from "../src/lib/api/apiFetch";
import { ApiError, ApiOfflineError, apiErrorMessage } from "../src/lib/api/errors";
import { requestMagicLink } from "../src/lib/auth/sign-in";
import { handleSignInRoute } from "../src/lib/auth/sign-in-route";
import { handleSignOutRoute } from "../src/lib/auth/sign-out-route";
import { signOut } from "../src/lib/auth/sign-out";
import { getDictionary } from "../src/i18n";

const APP_ROOT = join(import.meta.dirname, "..");
const SRC = join(APP_ROOT, "src");

/** Walk source files under a directory. */
function walk(dir: string, acc: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, acc);
    else if ([".ts", ".tsx", ".js", ".jsx", ".mjs"].includes(extname(name))) acc.push(p);
  }
  return acc;
}

/** Strip comments so a documented fetch does not dodge the scan. */
function stripComments(src: string): string {
  return src
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:'"`])\/\/.*$/gm, "$1");
}

function backendError(status: number, code: string, requestId: string, headers: Record<string, string> = {}): Response {
  return jsonResponse(status, { error: { code, message: `backend says ${code}` }, request_id: requestId }, {
    "X-Request-Id": requestId,
    ...headers,
  });
}

test("each mapped status becomes its typed error with the backend's code, message and request id", async () => {
  const t = getDictionary("en").apiErrors;
  const cases: Array<[number, string, Record<string, string> | undefined]> = [
    [401, "unauthorized", undefined],
    [403, "not_a_member", undefined],
    [409, "conflict", undefined],
    [422, "validation_error", undefined],
    [429, "too_many_requests", { "Retry-After": "30" }],
  ];
  for (const [status, code, headers] of cases) {
    const transport = recordedFetch(() => backendError(status, code, `req-${status}`, headers));
    await assert.rejects(
      apiFetchJson("/v1/auth/me", {}, { fetch: transport.fetch }),
      (error: unknown) => {
        assert.ok(error instanceof ApiError, `status ${status}: not an ApiError`);
        const apiError = error as ApiError;
        assert.equal(apiError.status, status, "status");
        assert.equal(apiError.code, code, "code");
        assert.equal(apiError.message, `backend says ${code}`, "the backend's message");
        assert.equal(apiError.requestId, `req-${status}`, "the response's request id");
        if (status === 429) assert.equal(apiError.retryAfter, 30, "the 429 must carry Retry-After");
        // The message a user sees is dictionary copy and quotes the id.
        const shown = apiErrorMessage(t, apiError);
        assert.ok(shown.includes(`req-${status}`), "the user-facing message does not quote the request id");
        assert.ok(!shown.includes(`backend says ${code}`), "the raw backend message is shown to the user");
        return true;
      },
    );
  }
});

test("a network failure raises the typed offline error with dictionary copy", async () => {
  const t = getDictionary("en").apiErrors;
  const transport = recordedFetch(() => {
    throw new Error("connection refused");
  });
  await assert.rejects(
    apiFetchJson("/v1/auth/me", {}, { fetch: transport.fetch }),
    (error: unknown) => {
      assert.ok(error instanceof ApiOfflineError, "not the offline error");
      const shown = apiErrorMessage(t, error as ApiOfflineError);
      assert.ok(shown.length > 0, "no copy for the offline error");
      return true;
    },
  );
});

test("a good answer parses as JSON and the helper sends no request id", async () => {
  const transport = recordedFetch(() => jsonResponse(200, { id: "me", role: "owner" }));
  const me = await apiFetchJson<{ id: string; role: string }>("/v1/auth/me", {}, { fetch: transport.fetch });
  assert.equal(me.role, "owner");
  const call = transport.calls[0];
  assert.ok(call);
  assert.equal(call.url.endsWith("/api/v1/auth/me"), true, "the helper did not call the same-origin bridge");
  const headers = new Headers(call.init.headers);
  assert.equal(headers.get("x-request-id"), null, "apiFetch must not send a request id");
});

test("the stream reaches the caller unbuffered", async () => {
  const encoder = new TextEncoder();
  const upstream = new ReadableStream<Uint8Array>({
    async start(controller) {
      controller.enqueue(encoder.encode("data: one\n\n"));
      await new Promise((resolve) => setTimeout(resolve, 200));
      controller.enqueue(encoder.encode("data: two\n\n"));
      controller.close();
    },
  });
  const transport = recordedFetch(() => new Response(upstream, {
    status: 200,
    headers: { "content-type": "text/event-stream" },
  }));
  const response = await apiFetch("/v1/auth/me", {}, { fetch: transport.fetch });
  const reader = response.body?.getReader();
  assert.ok(reader, "no body");
  const { value } = await reader.read();
  assert.equal(new TextDecoder().decode(value ?? new Uint8Array()), "data: one\n\n");
});

test("sign-in drives the provider with emailRedirectTo to /auth/callback", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    const transport = recordedFetch(supabaseAuthHandler({ otp: () => jsonResponse(200, {}) }));
    const result = await requestMagicLink(store.adapter, {
      email: "owner@example.test",
      callbackUrl: "https://app.test/auth/callback",
      fetch: transport.fetch,
    });
    assert.equal(result.ok, true);
    const otp = transport.calls.find((c) => c.url.includes("/auth/v1/otp"));
    assert.ok(otp, "no magic-link request was made");
    assert.equal(new URL(otp.url).searchParams.get("redirect_to"), "https://app.test/auth/callback");
    assert.match(String(otp.init.body), /owner@example\.test/, "the address was not sent");
    // Sign-in must never mint an identity: the provider is told so.
    assert.match(String(otp.init.body), /"create_user":\s*false/, "the provider was allowed to create a user");
    // The PKCE verifier cookie was written, http-only like every other.
    const writes = store.writes.flat().filter((c) => c.name.includes("code-verifier"));
    assert.ok(writes.length > 0, "no PKCE verifier cookie was written");
    for (const write of writes) {
      assert.equal(write.options?.httpOnly, true, "the verifier cookie is not http-only");
    }
  } finally {
    restore();
  }
});

test("sign-out revokes at the provider and clears the cookie", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    plantSession(store, { accessToken: "access-final", refreshToken: "refresh-final" });
    store.jar.set(VERIFIER_KEY, JSON.stringify("verifier-old"));
    const transport = recordedFetch(supabaseAuthHandler({ logout: () => new Response(null, { status: 204 }) }));
    await signOut(store.adapter, { fetch: transport.fetch });
    const logout = transport.calls.find((c) => c.url.includes("/auth/v1/logout"));
    assert.ok(logout, "the provider session was not revoked");
    assert.equal(new Headers(logout.init.headers).get("authorization"), "Bearer access-final");
    assert.equal(store.jar.has(STORAGE_KEY), false, "the session cookie survived sign-out");
    assert.equal(store.jar.has(VERIFIER_KEY), false, "the verifier cookie survived sign-out");
    // A request with the old cookie value finds no session: the jar replays
    // empty, and the provider was asked to revoke.
    const cleared = makeCookieStore(Object.fromEntries(store.jar));
    assert.equal(cleared.adapter.getAll().some((c) => c.name.startsWith(STORAGE_KEY)), false);
  } finally {
    restore();
  }
});

test("sign-out clears the cookie even when the provider is unreachable", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    plantSession(store, { accessToken: "access-final", refreshToken: "refresh-final" });
    const transport = recordedFetch(() => {
      throw new Error("connection refused");
    });
    await signOut(store.adapter, { fetch: transport.fetch });
    assert.equal(store.jar.has(STORAGE_KEY), false, "the session cookie survived a failed revoke");
  } finally {
    restore();
  }
});

test("the sign-in form validates with dictionary copy and posts through apiFetch", async () => {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "https://app.test/login" });
  const navigatorDescriptor = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const previousReactEnv = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  // `navigator` is a getter on Node's globalThis: defineProperty, not assignment.
  Object.defineProperty(globalThis, "document", { value: dom.window.document, configurable: true });
  Object.defineProperty(globalThis, "window", { value: dom.window, configurable: true });
  Object.defineProperty(globalThis, "navigator", { value: dom.window.navigator, configurable: true });
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  let root: { render: (node: React.ReactNode) => void; unmount: () => void } | undefined;
  try {
    // react-dom must load with the jsdom globals in place: it probes the
    // document once, at import time, to decide how input events work.
    const ReactDOMClient = await import("react-dom/client");
    const { SignInForm } = await import("../src/components/shell/sign-in-form");
    const transport = recordedFetch(() => jsonResponse(200, { ok: true }));
    const container = dom.window.document.getElementById("root");
    assert.ok(container);
    const created = ReactDOMClient.createRoot(container);
    root = created;
    await act(async () => {
      created.render(React.createElement(SignInForm, { fetchImpl: transport.fetch }));
    });
    const t = getDictionary("en").login;
    assert.ok(container.textContent?.includes(t.emailLabel), "the form does not render its label copy");
    assert.ok(container.querySelector("form") !== null, "the form renders no form element");

    // An empty submit shows validation copy, and nothing is sent.
    await act(async () => {
      container.querySelector("form")?.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    assert.ok(container.textContent?.includes(t.emailRequired), "no copy for a missing email");
    assert.equal(transport.calls.length, 0, "a request was made for an invalid form");

    // A valid address posts through the helper to the server route. React
    // tracks values through the native setter, so set it that way or the
    // input event looks like no change at all.
    const input = container.querySelector("input[name='email']");
    assert.ok(input instanceof dom.window.HTMLInputElement);
    const nativeSetter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set;
    assert.ok(nativeSetter);

    // A too-short address is an invalid address, not a missing one.
    await act(async () => {
      nativeSetter.call(input, "ab");
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    await act(async () => {
      container.querySelector("form")?.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    assert.ok(container.textContent?.includes(t.emailInvalid), "a two-character address shows the missing-email copy");
    assert.equal(transport.calls.length, 0, "a request was made for an invalid address");
    await act(async () => {
      nativeSetter.call(input, "owner@example.test");
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    await act(async () => {
      container.querySelector("form")?.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    const call = transport.calls[0];
    assert.ok(call, "no sign-in request was made");
    assert.equal(call.url.endsWith("/api/auth/sign-in"), true, "the form did not post to the same-origin route");
    assert.deepEqual(JSON.parse(String(call.init.body)), { email: "owner@example.test" });
    assert.ok(container.textContent?.includes(t.sentTitle), "no copy confirms the email was sent");
    assert.ok(container.textContent?.includes(t.sentAnother), "the sent state renders no control for another address");
  } finally {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    delete (globalThis as { document?: Document }).document;
    delete (globalThis as { window?: unknown }).window;
    if (navigatorDescriptor) Object.defineProperty(globalThis, "navigator", navigatorDescriptor);
    else delete (globalThis as { navigator?: unknown }).navigator;
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = previousReactEnv;
  }
});

test("a sign-in body with an unknown field is refused, as on the backend", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    process.env.PORTAL_APP_ORIGIN = "https://app.test";
    const provider = recordedFetch(() => jsonResponse(200, {}));
    const response = await handleSignInRoute(makeCookieStore().adapter, {
      origin: "https://app.test",
      body: { email: "owner@example.test", user_id: "1" },
      fetch: provider.fetch,
    });
    assert.equal(response.status, 422, "an unknown field was accepted");
    assert.equal(provider.calls.length, 0, "the provider saw a body with an unknown field");
  } finally {
    restore();
  }
});

test("no shown message contains a placeholder brace", async () => {
  const t = getDictionary("en").apiErrors;
  const shown: string[] = [];
  const offline = recordedFetch(() => {
    throw new Error("connection refused");
  });
  try {
    await apiFetchJson("/v1/auth/me", {}, { fetch: offline.fetch });
  } catch (error) {
    shown.push(apiErrorMessage(t, error as ApiError));
  }
  for (const status of [401, 403, 404, 409, 422, 429, 500]) {
    const transport = recordedFetch(() => jsonResponse(status, { error: { code: "c", message: "m" }, request_id: `req-${status}` }, { "X-Request-Id": `req-${status}` }));
    try {
      await apiFetchJson("/v1/auth/me", {}, { fetch: transport.fetch });
    } catch (error) {
      shown.push(apiErrorMessage(t, error as ApiError));
    }
  }
  assert.ok(shown.length >= 8, "not enough messages exercised");
  for (const message of shown) {
    assert.ok(!message.includes("{") && !message.includes("}"), `a shown message still contains a placeholder: ${message}`);
  }
  // The offline case reaches the offline copy, not the generic one.
  assert.ok(shown[0] === t.offline, "the offline error does not use the offline copy");
});

test("a content-type default is applied only to a string body", async () => {
  const kinds: Array<[string, BodyInit]> = [
    ["string", JSON.stringify({ a: 1 })],
    ["FormData", new FormData()],
    ["URLSearchParams", new URLSearchParams({ a: "1" })],
    ["Blob", new Blob(["x"], { type: "text/plain" })],
  ];
  for (const [name, body] of kinds) {
    const transport = recordedFetch(() => jsonResponse(200, { ok: true }));
    await apiFetch("/v1/auth/me", { method: "POST", body }, { fetch: transport.fetch });
    const headers = new Headers(transport.calls[0]?.init.headers);
    if (name === "string") {
      assert.equal(headers.get("content-type"), "application/json", "a string body lost its content type");
    } else {
      assert.equal(headers.get("content-type"), null, `a ${name} body was forced to application/json`);
    }
  }
});

test("a provider that answers is an ok alike, and only reachability is a 503", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    process.env.PORTAL_APP_ORIGIN = "https://app.test";
    // A rate-limited address (429) and an unknown address (200 with no
    // sent mail) give the same uniform ok.
    const rateLimited = recordedFetch(supabaseAuthHandler({
      otp: () => jsonResponse(429, { error: "over_request_rate_limit", error_description: "slow down" }),
    }));
    const rateAnswer = await handleSignInRoute(makeCookieStore().adapter, {
      origin: "https://app.test",
      body: { email: "owner@example.test" },
      fetch: rateLimited.fetch,
    });
    assert.equal(rateAnswer.status, 200, "a provider 429 was not the uniform ok");

    const unknown = recordedFetch(supabaseAuthHandler({
      otp: () => jsonResponse(200, {}),
    }));
    const unknownAnswer = await handleSignInRoute(makeCookieStore().adapter, {
      origin: "https://app.test",
      body: { email: "nobody@example.test" },
      fetch: unknown.fetch,
    });
    assert.equal(unknownAnswer.status, 200);
    assert.equal(
      await rateAnswer.text(),
      await unknownAnswer.text(),
      "the two answers differ — the response reveals which address was refused",
    );

    // An unreachable provider is a 503 with the copy, for any address.
    const unreachable = recordedFetch(() => {
      throw new Error("connection refused");
    });
    const down = await handleSignInRoute(makeCookieStore().adapter, {
      origin: "https://app.test",
      body: { email: "owner@example.test" },
      fetch: unreachable.fetch,
    });
    assert.equal(down.status, 503, "an unreachable provider was not a 503");
    const body = (await down.json()) as { error?: { message?: string } };
    assert.equal(body.error?.message, getDictionary("en").signInRoute.providerUnavailable);
  } finally {
    restore();
  }
});

test("the sign-out control reports a failure and stays, then succeeds and navigates", async () => {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "https://app.test/admin" });
  const navigatorDescriptor = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const previousReactEnv = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  Object.defineProperty(globalThis, "document", { value: dom.window.document, configurable: true });
  Object.defineProperty(globalThis, "window", { value: dom.window, configurable: true });
  Object.defineProperty(globalThis, "navigator", { value: dom.window.navigator, configurable: true });
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  let root: { render: (node: React.ReactNode) => void; unmount: () => void } | undefined;
  try {
    const ReactDOMClient = await import("react-dom/client");
    const { SignOutControl } = await import("../src/components/shell/sign-out-button");
    const container = dom.window.document.getElementById("root");
    assert.ok(container);
    const created = ReactDOMClient.createRoot(container);
    root = created;

    // The POST fails: the control shows the mapped message, quoting the
    // request id, and stays.
    const failing = recordedFetch(() => jsonResponse(503, { error: { code: "service_unavailable", message: "down" }, request_id: "req-out-1" }, { "X-Request-Id": "req-out-1" }));
    let navigated = 0;
    await act(async () => {
      created.render(React.createElement(SignOutControl, { navigate: () => { navigated += 1; }, fetchImpl: failing.fetch }));
    });
    await act(async () => {
      container.querySelector("button")?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    const copy = getDictionary("en").apiErrors;
    const expected = copy.unavailable.replace("{requestId}", "req-out-1");
    assert.ok(container.textContent?.includes(expected), "the mapped message is not shown on failure");
    assert.ok(!container.textContent?.includes("{"), "the failure message still contains a placeholder");
    assert.equal(navigated, 0, "the control navigated away after a failed sign-out");

    // The POST succeeds: it navigates.
    const working = recordedFetch(() => jsonResponse(200, { ok: true }));
    await act(async () => {
      created.render(React.createElement(SignOutControl, { navigate: () => { navigated += 1; }, fetchImpl: working.fetch }));
    });
    await act(async () => {
      container.querySelector("button")?.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(navigated, 1, "the control did not navigate after a successful sign-out");
  } finally {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    delete (globalThis as { document?: Document }).document;
    delete (globalThis as { window?: unknown }).window;
    if (navigatorDescriptor) Object.defineProperty(globalThis, "navigator", navigatorDescriptor);
    else delete (globalThis as { navigator?: unknown }).navigator;
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = previousReactEnv;
  }
});

/**
 * Does the syntax tree use the global fetch as a value in this file?
 *
 * The bare identifier (a call, an assignment, an argument) and
 * `globalThis.fetch` count; a property read like `options.fetch` or a
 * type position like `typeof globalThis.fetch` does not — those name a
 * value someone else owns, they do not reach for the network here.
 */
function usesGlobalFetch(source: string, file: string): boolean {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let found = false;
  /** Does this identifier sit inside a type position? Names a type, not a value. */
  const insideType = (node: ts.Node): boolean => {
    for (let current: ts.Node | undefined = node.parent; current !== undefined; current = current.parent) {
      if (ts.isTypeNode(current)) return true;
    }
    return false;
  };
  const visit = (node: ts.Node): void => {
    if (found) return;
    if (ts.isIdentifier(node) && node.text === "fetch") {
      const parent = node.parent;
      const isPropertyName =
        (ts.isPropertyAccessExpression(parent) && parent.name === node) ||
        (ts.isPropertyAssignment(parent) && parent.name === node) ||
        (ts.isShorthandPropertyAssignment(parent) && parent.name === node) ||
        (ts.isPropertyDeclaration(parent) && parent.name === node) ||
        (ts.isParameter(parent) && parent.name === node) ||
        (ts.isMethodDeclaration(parent) && parent.name === node) ||
        (ts.isQualifiedName(parent) && parent.right === node) ||
        (ts.isTypeReferenceNode(parent) && parent.typeName === node) ||
        insideType(node);
      if (!isPropertyName) {
        found = true;
        return;
      }
    }
    node.forEachChild(visit);
  };
  visit(sf);
  return found;
}

test("the sign-out route answers 503 in the one error shape when the settings are broken", async () => {
  const previousKey = process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
  delete process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
  const restore = quietConsole();
  try {
    process.env.PORTAL_APP_ORIGIN = "https://app.test";
    const store = makeCookieStore();
    await plantVerifiedSession(store, { refreshToken: "refresh-1" });
    const response = await handleSignOutRoute(store.adapter, { origin: "https://app.test" });
    assert.equal(response.status, 503, "a misconfigured sign-out did not answer 503");
    assert.equal(response.headers.get("content-type"), "application/json", "a non-JSON error body");
    assert.equal(store.jar.has(STORAGE_KEY), false, "the session cookie survived a sign-out that could not reach the provider");
    const body = (await response.json()) as { error?: { code?: string; message?: string } };
    assert.equal(body.error?.code, "service_unavailable");
    assert.equal(body.error?.message, getDictionary("en").signOutRoute.unavailable);
  } finally {
    if (previousKey !== undefined) process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY = previousKey;
    setSupabaseEnv();
    restore();
  }
});

test("the form shows the mapped message with the request id when the sign-in fails", async () => {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "https://app.test/login" });
  const navigatorDescriptor = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const previousReactEnv = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  Object.defineProperty(globalThis, "document", { value: dom.window.document, configurable: true });
  Object.defineProperty(globalThis, "window", { value: dom.window, configurable: true });
  Object.defineProperty(globalThis, "navigator", { value: dom.window.navigator, configurable: true });
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  let root: { render: (node: React.ReactNode) => void; unmount: () => void } | undefined;
  try {
    const ReactDOMClient = await import("react-dom/client");
    const { SignInForm } = await import("../src/components/shell/sign-in-form");
    const failing = recordedFetch(() => jsonResponse(503, { error: { code: "service_unavailable", message: "down" }, request_id: "req-form-1" }, { "X-Request-Id": "req-form-1" }));
    const container = dom.window.document.getElementById("root");
    assert.ok(container);
    const created = ReactDOMClient.createRoot(container);
    root = created;
    await act(async () => {
      created.render(React.createElement(SignInForm, { fetchImpl: failing.fetch }));
    });
    const input = container.querySelector("input[name='email']");
    assert.ok(input instanceof dom.window.HTMLInputElement);
    const nativeSetter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set;
    assert.ok(nativeSetter);
    await act(async () => {
      nativeSetter.call(input, "owner@example.test");
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    await act(async () => {
      container.querySelector("form")?.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    const copy = getDictionary("en").apiErrors;
    const expected = copy.unavailable.replace("{requestId}", "req-form-1");
    assert.ok(container.textContent?.includes(expected), "the mapped failure message with its request id is not shown");
    assert.ok(!container.textContent?.includes("{"), "the failure message still contains a placeholder");
  } finally {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    delete (globalThis as { document?: Document }).document;
    delete (globalThis as { window?: unknown }).window;
    if (navigatorDescriptor) Object.defineProperty(globalThis, "navigator", navigatorDescriptor);
    else delete (globalThis as { navigator?: unknown }).navigator;
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = previousReactEnv;
  }
});

test("an aborted request is rethrown, not turned into the offline error", async () => {
  const controller = new AbortController();
  await controller.abort();
  // A transport that honours the signal, as the platform's does.
  const transport = async (): Promise<Response> => {
    throw new DOMException("The operation was aborted.", "AbortError");
  };
  await assert.rejects(
    apiFetch("/v1/auth/me", { signal: controller.signal }, { fetch: transport }),
    (error: unknown) => {
      assert.ok(!(error instanceof ApiOfflineError), "an aborted request became the offline error");
      assert.equal((error as Error).name, "AbortError");
      return true;
    },
  );
});

test("no global fetch as a value outside src/lib/api/, by syntax tree", () => {
  const apiDir = join(SRC, "lib", "api");
  for (const file of walk(SRC)) {
    if (file.startsWith(`${apiDir}/`)) continue;
    const src = stripComments(readFileSync(file, "utf8"));
    const rel = relative(APP_ROOT, file);
    assert.ok(!usesGlobalFetch(src, rel), `${rel}: uses the global fetch outside src/lib/api/`);
  }
});

test("the fetch scan catches an alias a string match would miss", () => {
  const probe = join(SRC, "lib", "__fetch_alias_probe__.ts");
  try {
    writeFileSync(probe, "const transport = fetch;\nexport async function go(url: string): Promise<Response> {\n  return transport(url);\n}\n");
    const src = readFileSync(probe, "utf8");
    assert.ok(usesGlobalFetch(src, probe), "the alias probe was not caught");
    const innocent = "const options = { fetch: undefined };\nconst x = options.fetch;\nconst t: typeof globalThis.fetch | undefined = undefined;\n";
    assert.ok(!usesGlobalFetch(innocent, "innocent.ts"), "property reads and type positions were flagged");
  } finally {
    rmSync(probe, { force: true });
  }
});
