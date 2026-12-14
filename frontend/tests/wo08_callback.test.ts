// WO-08 AC-2 — /auth/callback: exchange the code, redirect only to a
// relative same-origin `next`.
//
// Contract:
//   - a valid `next` is honoured exactly (path, query, hash)
//   - an absolute URL, a protocol-relative path, a backslash, an encoded
//     slash or backslash, a malformed escape, or anything without a leading
//     "/" falls back to "/"
//   - a live code exchanges for a session and redirects to `next`
//   - a missing, used or expired code leaves no session, redirects once to
//     the error page (no loop), and the verifier cookie is gone afterwards

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  STORAGE_KEY,
  VERIFIER_KEY,
  makeCookieStore,
  recordedFetch,
  jsonResponse,
  supabaseAuthHandler,
  setSupabaseEnv,
  quietConsole,
  storedSession,
} from "./wo08_helpers";
import { safeNextPath } from "../src/lib/auth/next-path";
import { handleAuthCallback, resolveCallbackRedirect, CALLBACK_ERROR_PATH, UNAVAILABLE_REASON } from "../src/lib/auth/callback";
import { callbackErrorCopy, CallbackErrorView } from "../src/app/auth/callback/error/page";
import * as ReactDOMServer from "react-dom/server";
import * as React from "react";
import { getDictionary } from "../src/i18n";

const ERROR_PAGE = "/auth/callback/error";

test("a relative same-origin next is honoured with its query and hash", () => {
  assert.equal(safeNextPath("/admin/projects?tab=1"), "/admin/projects?tab=1");
  assert.equal(safeNextPath("/"), "/");
  assert.equal(safeNextPath("/p/abc?x=1#frag"), "/p/abc?x=1#frag");
});

test("every open-redirect shape falls back to /", () => {
  const refused = [
    "//evil.example",
    "https://evil.example",
    "https://evil.example/x",
    "/\\evil.example",
    "/%2f%2fevil.example",
    "/%2Fevil.example",
    "/a%2Fb",
    "/%5cevil.example",
    "/%5Cevil.example",
    "admin/projects",
    "evil.example",
    "\\\\evil.example",
    "/%zz",
    "",
    null,
    undefined,
    42 as unknown as string,
  ];
  for (const value of refused) {
    assert.equal(safeNextPath(value), "/", `next=${JSON.stringify(value)} must fall back to /`);
  }
});

test("control characters are refused before anything else: the URL parser deletes them", async () => {
  // searchParams.get decodes %09/%0d/%0a into raw tab/CR/LF, which the URL
  // parser then deletes before reading the authority — turning "/\t/evil"
  // into "//evil". Every control shape lands on /.
  const evil = ["/%09/evil.example", "/%0d/evil.example", "/%0a/evil.example", "/%09%09/evil.example"];
  for (const next of evil) {
    const decoded = new URLSearchParams(`next=${next}`).get("next");
    assert.equal(safeNextPath(decoded), "/", `decoded ${next} must fall back to /`);
  }
  // And the second wall: whatever the validator returns, the redirect URL
  // the route would build stays on the request's origin.
  for (const next of evil) {
    const decoded = new URLSearchParams(`next=${next}`).get("next") ?? "/";
    assert.equal(safeNextPath(decoded), "/", `${next} did not fall back to / at the validator`);
    const target = resolveCallbackRedirect(safeNextPath(decoded), "https://app.test");
    assert.equal(target.origin, "https://app.test", `${next} resolved off-site`);
    assert.equal(target.pathname, "/", `${next} did not fall back to /`);
  }
  // The raw form too — a literal tab in the string, undecoded.
  assert.equal(safeNextPath("/\t/evil.example"), "/", "a literal tab was not refused at the validator");
  // A direct assault on the second wall: a redirectTo that is somehow
  // off-site is forced back to /.
  assert.equal(resolveCallbackRedirect("//evil.example", "https://app.test").href, "https://app.test/");
  assert.equal(resolveCallbackRedirect("https://evil.example/x", "https://app.test").href, "https://app.test/");
  // The honest paths still work.
  assert.equal(resolveCallbackRedirect("/admin/projects?tab=1", "https://app.test").href, "https://app.test/admin/projects?tab=1");
  assert.equal(CALLBACK_ERROR_PATH, "/auth/callback/error");
});

test("a live code exchanges for a session and redirects to the validated next", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore({
      [VERIFIER_KEY]: JSON.stringify("verifier-1"),
      [`${STORAGE_KEY}-flow-abcdef123456-code-verifier`]: JSON.stringify("verifier-flow"),
      [`${STORAGE_KEY}-flows-code-verifier`]: JSON.stringify(["abcdef123456"]),
    });
    const transport = recordedFetch(
      supabaseAuthHandler({
        exchange: () => jsonResponse(200, {
          access_token: "access-1",
          token_type: "bearer",
          expires_in: 3600,
          refresh_token: "refresh-1",
          user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
        }),
      }),
    );
    const result = await handleAuthCallback(store.adapter, {
      code: "auth-code-1",
      next: "/admin/projects?tab=1",
      fetch: transport.fetch,
    });
    assert.equal(result.ok, true);
    assert.equal(result.redirectTo, "/admin/projects?tab=1");
    // The exchange reached the provider with the verifier from the cookie.
    const exchange = transport.calls.find((c) => c.url.includes("grant_type=pkce"));
    assert.ok(exchange, "no code exchange was made");
    assert.match(String(exchange.init.body), /auth-code-1/, "the code was not sent");
    assert.match(String(exchange.init.body), /verifier-1/, "the PKCE verifier was not sent");
    // A session cookie now exists, whole.
    const stored = storedSession(store.jar, STORAGE_KEY);
    assert.match(stored, /access-1/, "no session was stored");
    // Every verifier cookie is gone: the fixed one the library removes,
    // and the per-flow slots and index this sweep added.
    assert.equal(store.jar.has(VERIFIER_KEY), false, "the verifier cookie survived a successful exchange");
    for (const name of store.jar.keys()) {
      assert.ok(!name.endsWith("-code-verifier"), `verifier cookie ${name} survived a successful exchange`);
    }
  } finally {
    restore();
  }
});

test("a dead code (expired or already used) leaves no session and lands on the error page", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    for (const dead of [400, 401]) {
      const store = makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1") });
      const transport = recordedFetch(
        supabaseAuthHandler({
          exchange: () => jsonResponse(dead, { error: "invalid_grant", error_description: "Invalid authorization code" }),
        }),
      );
      const result = await handleAuthCallback(store.adapter, {
        code: "auth-code-dead",
        next: "/admin/projects",
        fetch: transport.fetch,
      });
      assert.equal(result.ok, false, `status ${dead}: a dead code must not report success`);
      assert.equal(result.redirectTo, ERROR_PAGE, `status ${dead}: must land on the error page`);
      assert.equal(store.jar.has(STORAGE_KEY), false, `status ${dead}: a session cookie was stored anyway`);
      assert.equal(store.jar.has(VERIFIER_KEY), false, `status ${dead}: the verifier cookie survived a dead code`);
    }
  } finally {
    restore();
  }
});

test("a missing code never reaches the provider and still clears the verifier", async () => {
  setSupabaseEnv();
  const store = makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1") });
  const transport = recordedFetch(() => {
    throw new Error("the provider must not be called without a code");
  });
  const result = await handleAuthCallback(store.adapter, { code: null, next: "/admin", fetch: transport.fetch });
  assert.equal(result.ok, false);
  assert.equal(result.redirectTo, ERROR_PAGE);
  assert.equal(transport.calls.length, 0, "a provider call was made without a code");
  assert.equal(store.jar.has(VERIFIER_KEY), false, "the verifier cookie survived a missing code");
});

test("a transient provider failure keeps the verifier: the link works when opened again", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1") });
    // A transport failure (status 0), twice: retried once, then the
    // unavailable page — and the verifier survives.
    const down = recordedFetch(() => {
      throw new Error("connection refused");
    });
    const result = await handleAuthCallback(store.adapter, { code: "auth-code-1", next: "/admin", fetch: down.fetch });
    assert.equal(result.ok, false);
    assert.equal(result.redirectTo, `${CALLBACK_ERROR_PATH}?reason=${UNAVAILABLE_REASON}`);
    assert.equal(store.jar.has(VERIFIER_KEY), true, "the verifier was burned by a transport failure");
    assert.equal(store.jar.has(STORAGE_KEY), false, "a session appeared anyway");
    // The retry happened: two exchange attempts in the log.
    assert.equal(down.calls.filter((c) => c.url.includes("grant_type=pkce")).length, 2, "the exchange was not retried once");
  } finally {
    restore();
  }
});

test("a provider 5xx is transient too; a 5xx that recovers succeeds on the retry", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    // 500 then 500: unavailable page, verifier kept.
    const failing = makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1") });
    let attempts = 0;
    const transport = recordedFetch(supabaseAuthHandler({
      exchange: () => { attempts += 1; return jsonResponse(500, { error: "internal" }); },
    }));
    const result = await handleAuthCallback(failing.adapter, { code: "auth-code-1", next: "/admin", fetch: transport.fetch });
    assert.equal(result.redirectTo, `${CALLBACK_ERROR_PATH}?reason=${UNAVAILABLE_REASON}`);
    assert.equal(failing.jar.has(VERIFIER_KEY), true, "the verifier was burned by a provider 5xx");
    assert.equal(attempts, 2);

    // 500 then success: the retry exchanges and redirects to next.
    const recovering = makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1") });
    let round = 0;
    const recoveringTransport = recordedFetch(supabaseAuthHandler({
      exchange: () => {
        round += 1;
        return round === 1
          ? jsonResponse(500, { error: "internal" })
          : jsonResponse(200, {
              access_token: "access-recovered",
              token_type: "bearer",
              expires_in: 3600,
              refresh_token: "refresh-recovered",
              user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
            });
      },
    }));
    const recovered = await handleAuthCallback(recovering.adapter, { code: "auth-code-1", next: "/admin/projects", fetch: recoveringTransport.fetch });
    assert.equal(recovered.ok, true, "a recovered provider did not complete the sign-in");
    assert.equal(recovered.redirectTo, "/admin/projects");
    assert.equal(recovering.jar.has(VERIFIER_KEY), false, "a successful exchange left the verifier behind");
  } finally {
    restore();
  }
});

test("a definitive answer on the retry burns the verifier: the first attempt was lost in transit", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1") });
    let round = 0;
    const transport = recordedFetch(supabaseAuthHandler({
      exchange: () => {
        round += 1;
        return round === 1
          ? jsonResponse(500, { error: "internal" }) // lost in transit
          : jsonResponse(400, { error: "invalid_grant", error_description: "code already used" }); // consumed
      },
    }));
    const result = await handleAuthCallback(store.adapter, { code: "auth-code-1", next: "/admin", fetch: transport.fetch });
    assert.equal(result.ok, false);
    assert.equal(result.redirectTo, CALLBACK_ERROR_PATH, "a consumed code landed on the unavailable page");
    assert.equal(store.jar.has(VERIFIER_KEY), false, "a dead verifier was kept");
    assert.equal(store.jar.has(STORAGE_KEY), false);
  } finally {
    restore();
  }
});

test("the unavailable landing page says the link still works, and the dead-code page stays honest", () => {
  const t = getDictionary("en").auth;
  const unavailable = callbackErrorCopy("unavailable");
  assert.equal(unavailable.title, t.callbackUnavailableTitle);
  const dead = callbackErrorCopy(undefined);
  assert.equal(dead.title, t.callbackErrorTitle);
  assert.notEqual(dead.title, unavailable.title, "the two landing reasons share copy");
  const markup = ReactDOMServer.renderToStaticMarkup(React.createElement(CallbackErrorView, unavailable)).replace(/&#x27;/g, "'");
  assert.ok(markup.includes(t.callbackUnavailableTitle), "the unavailable page misses its title copy");
  assert.ok(markup.includes(t.callbackUnavailableBody), "the unavailable page misses its body copy");
});

test("the redirect target is always a relative path on this origin", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore({
      [VERIFIER_KEY]: JSON.stringify("verifier-1"),
      [`${STORAGE_KEY}-flow-abcdef123456-code-verifier`]: JSON.stringify("verifier-flow"),
      [`${STORAGE_KEY}-flows-code-verifier`]: JSON.stringify(["abcdef123456"]),
    });
    const transport = recordedFetch(
      supabaseAuthHandler({
        exchange: () => jsonResponse(200, {
          access_token: "access-1",
          token_type: "bearer",
          expires_in: 3600,
          refresh_token: "refresh-1",
          user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
        }),
      }),
    );
    for (const evil of ["//evil.example", "https://evil.example", "/\\evil.example"]) {
      const result = await handleAuthCallback(store.adapter, { code: "auth-code-1", next: evil, fetch: transport.fetch });
      assert.ok(result.redirectTo.startsWith("/") && !result.redirectTo.startsWith("//"), `redirected to ${result.redirectTo}`);
      assert.notEqual(result.redirectTo, evil);
    }
  } finally {
    restore();
  }
});
