// WO-08 AC-1 — the session: PKCE, one http-only cookie, refreshed in the
// proxy, no Supabase client in the browser.
//
// Contract:
//   - one factory creates every Supabase client and always passes the
//     cookie options, so every cookie the application sets is HttpOnly,
//     SameSite=Lax and Secure (proved by driving a real code exchange
//     through the real library with a recorded transport, and reading every
//     cookie write the library makes)
//   - the session is refreshed in src/proxy.ts: an expired access token in
//     the store comes back refreshed, through the same cookie rules
//   - the proxy's matcher lets pages and the bridge both see the refresh
//   - no Supabase client runs in the browser: no browser-client import, no
//     localStorage, sessionStorage or document.cookie anywhere in src/
//   - a file that declares "use client" never imports the Supabase module
//     or the session helpers

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, extname, relative } from "node:path";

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
  storedSession,
  withJwks,
  jwksResponse,
  legacyAnonKey,
  serviceRoleKey,
  SUPABASE_URL,
} from "./wo08_helpers";
import { NextRequest } from "next/server";
import { applyPendingHeaders } from "../src/lib/supabase/next-adapters";
import { supabaseConfig, SupabaseSettingsError } from "../src/lib/utils/settings";
import { createSupabaseClient, SUPABASE_COOKIE_OPTIONS } from "../src/lib/supabase/client";
import { refreshSession } from "../src/lib/auth/proxy-session";
import { readSession, SessionUnverifiableError } from "../src/lib/auth/session";
import { proxy } from "../src/proxy";
import { signedAccessToken } from "./wo08_helpers";

const APP_ROOT = join(import.meta.dirname, "..");
const SRC = join(APP_ROOT, "src");

/** Recursively list source files under a directory. */
function walk(dir: string, acc: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, acc);
    else if ([".ts", ".tsx", ".js", ".jsx", ".mjs"].includes(extname(name))) acc.push(p);
  }
  return acc;
}

test("the factory routes a code exchange into http-only cookies through the library's own options", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1") });
    const transport = recordedFetch(
      supabaseAuthHandler({
        exchange: () => jsonResponse(200, {
          access_token: "access-fresh",
          token_type: "bearer",
          expires_in: 3600,
          refresh_token: "refresh-fresh",
          user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
        }),
      }),
    );
    const client = createSupabaseClient(store.adapter, { fetch: transport.fetch });
    const { error } = await client.auth.exchangeCodeForSession("auth-code-1");
    assert.equal(error, null, `exchange failed: ${String(error)}`);

    // Every cookie the application sets flows through the factory's options.
    assert.ok(store.writes.length > 0, "no cookie was written by the exchange");
    for (const call of store.writes) {
      for (const cookie of call) {
        assert.deepEqual(
          { httpOnly: cookie.options?.httpOnly, sameSite: cookie.options?.sameSite, secure: cookie.options?.secure, path: cookie.options?.path },
          { httpOnly: true, sameSite: "lax", secure: true, path: "/" },
          `cookie ${cookie.name} was not written with the session cookie options`,
        );
      }
    }
    const names = store.writes.flat().map((c) => c.name);
    assert.ok(names.some((n) => n.startsWith(STORAGE_KEY)), "the session cookie was not written");
    // The session is whole: the stored value carries access and refresh tokens.
    const stored = storedSession(store.jar, STORAGE_KEY);
    assert.match(stored, /access-fresh/, "stored session has no access token");
    assert.match(stored, /refresh-fresh/, "stored session has no refresh token");
    // No token ever sits in a value the page could read through a URL.
    for (const [name, value] of store.jar) {
      if (/code-verifier/.test(name)) continue;
      assert.doesNotMatch(value, /localStorage|sessionStorage/, `cookie ${name} mentions browser storage`);
    }
  } finally {
    restore();
  }
});

test("the cookie options are the http-only session options, and cannot silently loosen", () => {
  assert.equal(SUPABASE_COOKIE_OPTIONS.httpOnly, true);
  assert.equal(SUPABASE_COOKIE_OPTIONS.sameSite, "lax");
  assert.equal(SUPABASE_COOKIE_OPTIONS.secure, true);
});

test("the proxy refreshes an expired session before anything renders", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    await plantVerifiedSession(store, { expiresIn: -60 });
    const renewedToken = await signedAccessToken();
    const transport = recordedFetch(
      withJwks(supabaseAuthHandler({
        refresh: () => jsonResponse(200, {
          access_token: renewedToken,
          token_type: "bearer",
          expires_in: 3600,
          refresh_token: "refresh-renewed",
          user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
        }),
      })),
    );
    await refreshSession(store.adapter, { fetch: transport.fetch });
    assert.ok(
      transport.calls.some((c) => c.url.includes("/auth/v1/token") && c.url.includes("grant_type=refresh_token")),
      "the proxy session check never refreshed the expired token",
    );
    const renewed = storedSession(store.jar, STORAGE_KEY);
    assert.ok(renewed.includes(renewedToken), "the refreshed session was not written back to cookies");
  } finally {
    restore();
  }
});


test("a valid unexpired session costs the provider nothing in the proxy", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    // Warm the library's own process-wide key-set cache: whichever earlier
    // test did it first, this pass leaves it warm either way.
    const warmStore = makeCookieStore();
    await plantVerifiedSession(warmStore);
    await refreshSession(warmStore.adapter, {
      fetch: recordedFetch(withJwks(() => jsonResponse(200, {}))).fetch,
    });
    // A fresh client, a fresh transport: the library's cache, not mine.
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    await refreshSession(store.adapter, { fetch: transport.fetch });
    assert.equal(
      transport.calls.length,
      0,
      `a valid unexpired session on a fresh client still made ${transport.calls.length} provider calls (expected zero)`,
    );
  } finally {
    restore();
  }
});

test("the cache-prevention headers the library hands over reach the response", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    await plantVerifiedSession(store, { expiresIn: -60 });
    const renewedToken = await signedAccessToken();
    // The proxy's adapter shape: plain functions, headers captured.
    const pending = new Headers();
    const adapter = {
      getAll: () => store.adapter.getAll(),
      setAll: (cookies: { name: string; value: string; options?: Record<string, unknown> }[], headers?: Record<string, string>) => {
        store.adapter.setAll(cookies);
        for (const [name, value] of Object.entries(headers ?? {})) pending.set(name, value);
      },
    };
    const transport = recordedFetch(withJwks(supabaseAuthHandler({
      refresh: () => jsonResponse(200, {
        access_token: renewedToken,
        token_type: "bearer",
        expires_in: 3600,
        refresh_token: "refresh-renewed",
        user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
      }),
    })));
    await refreshSession(adapter, { fetch: transport.fetch });
    // The library handed cache-prevention headers over with the write.
    assert.match(pending.get("cache-control") ?? "", /no-store/, "the library's cache-prevention headers were dropped");
    // And the route-side helper stamps them onto the response it returns.
    const response = new Response(null, { status: 200 });
    applyPendingHeaders(response, pending);
    assert.match(response.headers.get("cache-control") ?? "", /no-store/);
    assert.equal(response.headers.get("pragma"), "no-cache");
    // Never over a header the response already carries.
    const own = new Response(null, { status: 200, headers: { "cache-control": "public" } });
    applyPendingHeaders(own, pending);
    assert.equal(own.headers.get("cache-control"), "public");
  } finally {
    restore();
  }
});

test("the Supabase settings are validated where they are used", () => {
  setSupabaseEnv();
  // The good cases pass.
  assert.deepEqual(supabaseConfig(), { url: SUPABASE_URL, publishableKey: process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY });
  const anon = supabaseConfig({ PORTAL_SUPABASE_URL: SUPABASE_URL, PORTAL_SUPABASE_PUBLISHABLE_KEY: legacyAnonKey() });
  assert.equal(anon.publishableKey.split(".").length, 3, "a legacy anon key must be accepted");

  const badUrls = [
    "http://pytest-project.supabase.co", // not https
    "pytest-project.supabase.co", // not a URL
    "https://pytest-project.supabase.co/auth/v1", // a path
    "https://pytest-project.supabase.co?x=1", // a query
  ];
  for (const url of badUrls) {
    assert.throws(
      () => supabaseConfig({ PORTAL_SUPABASE_URL: url, PORTAL_SUPABASE_PUBLISHABLE_KEY: "sb_publishable_x" }),
      /PORTAL_SUPABASE_URL/,
      `${url} was accepted`,
    );
  }
  const badKeys = [
    "sb_secret_pytest_0000000000000000000", // a secret key
    serviceRoleKey(), // a service-role JWT
    "header.payload.signature", // JWT-shaped but not anon (payload is not JSON)
  ];
  for (const key of badKeys) {
    assert.throws(
      () => supabaseConfig({ PORTAL_SUPABASE_URL: SUPABASE_URL, PORTAL_SUPABASE_PUBLISHABLE_KEY: key }),
      /PORTAL_SUPABASE_PUBLISHABLE_KEY/,
      `${key.slice(0, 24)}… was accepted`,
    );
  }
  assert.throws(
    () => supabaseConfig({ PORTAL_SUPABASE_URL: undefined, PORTAL_SUPABASE_PUBLISHABLE_KEY: "sb_publishable_x" }),
    /PORTAL_SUPABASE_URL/,
  );
  assert.throws(
    () => supabaseConfig({ PORTAL_SUPABASE_URL: SUPABASE_URL, PORTAL_SUPABASE_PUBLISHABLE_KEY: undefined }),
    /PORTAL_SUPABASE_PUBLISHABLE_KEY/,
  );
});

/**
 * The chunk cookies the library writes for a large session: one
 * "base64-" prefix on the whole encoded value, then raw slices of it
 * (MAX_CHUNK_SIZE 3180), exactly as @supabase/ssr's chunker does.
 */
function chunkedCookiesFor(accessToken: string): Array<{ name: string; value: string }> {
  const encoded = `base64-${Buffer.from(JSON.stringify({
    access_token: accessToken,
    token_type: "bearer",
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    refresh_token: "refresh-big",
    user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
  }), "utf8").toString("base64url")}`;
  const CHUNK = 3180;
  const cookies: Array<{ name: string; value: string }> = [];
  for (let index = 0; index * CHUNK < encoded.length; index += 1) {
    cookies.push({ name: `${STORAGE_KEY}.${index}`, value: encoded.slice(index * CHUNK, (index + 1) * CHUNK) });
  }
  return cookies;
}

test("a misconfigured Supabase setting is a settings error, not 'no session'", async () => {
  const previousKey = process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
  // delete, not assignment: process.env coerces undefined to the string "undefined"
  delete process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    await plantVerifiedSession(store); // a session exists; the setting is what is broken
    await assert.rejects(
      readSession(store.adapter),
      (error: unknown) => {
        assert.ok(error instanceof SupabaseSettingsError, "not the settings error");
        assert.match(error.message, /PORTAL_SUPABASE_PUBLISHABLE_KEY/);
        return true;
      },
    );
  } finally {
    if (previousKey !== undefined) process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY = previousKey;
    restore();
  }
});

test("an expired token is no session before the library is asked: the read-only path never burns the refresh token", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    await plantVerifiedSession(store, { refreshToken: "refresh-unburned", expiresIn: -60 });
    // A transport that would answer any request happily: if the expiry
    // pre-check were removed, the library would refresh here and this
    // count would go red.
    const renewed = await signedAccessToken();
    const transport = recordedFetch(withJwks(supabaseAuthHandler({
      refresh: () => jsonResponse(200, {
        access_token: renewed,
        token_type: "bearer",
        expires_in: 3600,
        refresh_token: "refresh-rotated-anyway",
        user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
      }),
    })));
    assert.equal(await readSession(store.adapter, { fetch: transport.fetch }), null);
    assert.equal(transport.calls.length, 0, "a library call was made for an expired token");
    assert.equal(store.jar.has(STORAGE_KEY), true, "the stored session was touched");

    // The stored word governs the read-only path: a session whose stored
    // expiry is past is no session even when the JWT inside is still
    // valid — without the pre-check this reads as a session and the test
    // goes red. Nothing is written either way: the refresh token is
    // never burned here.
    const stale = makeCookieStore();
    const validJwt = await signedAccessToken({ expiresIn: 3600 });
    plantSession(stale, { accessToken: validJwt, expiresIn: -60 });
    const writes: number[] = [];
    const staleAdapter = {
      getAll: () => stale.adapter.getAll(),
      setAll: (cookies: unknown[]) => writes.push(cookies.length),
    };
    assert.equal(await readSession(staleAdapter, { fetch: transport.fetch }), null, "a stored-expired session read as a session");
    assert.equal(transport.calls.length, 0, "a library call was made for a stored-expired token");
    assert.equal(writes.length, 0, "the read-only path wrote cookies");
  } finally {
    restore();
  }
});

test("the proxy writes every cookie of a multi-cookie batch onto the response", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    // A refresh token of 6,000 characters forces the session above one
    // cookie: the library writes the removal of the unchunked cookie and
    // chunks .0, .1, .2 … in one batch.
    const longRefresh = "r".repeat(6000);
    const store = makeCookieStore();
    const expiring = await signedAccessToken({ expiresIn: -60 });
    plantSessionRaw(store, {
      access_token: expiring,
      refresh_token: longRefresh,
      expires_at: Math.floor(Date.now() / 1000) - 60,
    });
    const renewed = await signedAccessToken();
    const transport = recordedFetch(withJwks(supabaseAuthHandler({
      refresh: () => jsonResponse(200, {
        access_token: renewed,
        token_type: "bearer",
        expires_in: 3600,
        refresh_token: longRefresh,
        user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
      }),
    })));
    const cookieHeader = [...store.jar].map(([name, value]) => `${name}=${value}`).join("; ");
    const request = new NextRequest("https://app.test/admin", { headers: { cookie: cookieHeader } });
    const response = await proxy(request, { fetch: transport.fetch });
    const setCookies = response.headers.getSetCookie();
    assert.ok(setCookies.length >= 2, `a chunked refresh produced only ${setCookies.length} Set-Cookie headers`);
    const written = setCookies.map((line) => line.split("=")[0] ?? "");
    const jarNames = [...store.jar].map(([name]) => name);
    // Every cookie the library wrote in its batch reaches the browser.
    const batchNames = store.writes.flat().map((c) => c.name);
    for (const name of new Set(batchNames)) {
      assert.ok(written.includes(name), `cookie ${name} of the batch was dropped from the response`);
    }
    assert.ok(jarNames.length > 0);
    for (const line of setCookies) {
      assert.match(line, /httponly/i, "a batch cookie is not http-only");
      assert.match(line, /samesite=lax/i);
      assert.match(line, /secure/i);
    }
  } finally {
    restore();
  }
});

function plantSessionRaw(
  store: ReturnType<typeof makeCookieStore>,
  session: { access_token: string; refresh_token: string; expires_at: number },
): void {
  const encoded = `base64-${Buffer.from(JSON.stringify({
    access_token: session.access_token,
    token_type: "bearer",
    expires_in: 3600,
    expires_at: session.expires_at,
    refresh_token: session.refresh_token,
    user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
  }), "utf8").toString("base64url")}`;
  store.jar.set(STORAGE_KEY, encoded);
}

test("a session the library stored as chunks is read, verified and forwarded", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    // A refresh whose renewed access token is large enough that the
    // library must chunk it — above 3,180 encoded characters.
    const bigToken = await signedAccessToken({ padding: 4000 });
    const store = makeCookieStore();
    await plantVerifiedSession(store, { expiresIn: -60 });
    const transport = recordedFetch(withJwks(supabaseAuthHandler({
      refresh: () => jsonResponse(200, {
        access_token: bigToken,
        token_type: "bearer",
        expires_in: 3600,
        refresh_token: "refresh-big",
        user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
      }),
    })));
    await refreshSession(store.adapter, { fetch: transport.fetch });
    const names = [...store.jar].map(([name]) => name);
    assert.ok(
      names.some((name) => /-auth-token\.\d+$/.test(name)),
      "the library did not chunk the large session — the fixture is too small to prove anything",
    );
    // The chunked session reads back and verifies.
    const session = await readSession(store.adapter);
    assert.ok(session !== null, "a chunked session is no session");
    assert.equal(session.accessToken, bigToken);
  } finally {
    restore();
  }
});

test("after the proxy refreshes a session into chunks, the request's cookie view still reads", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const bigToken = await signedAccessToken({ padding: 4000 });
    const store = makeCookieStore();
    await plantVerifiedSession(store, { expiresIn: -60 });
    const transport = recordedFetch(withJwks(supabaseAuthHandler({
      refresh: () => jsonResponse(200, {
        access_token: bigToken,
        token_type: "bearer",
        expires_in: 3600,
        refresh_token: "refresh-big",
        user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
      }),
    })));
    const cookieHeader = [...store.jar].map(([name, value]) => `${name}=${value}`).join("; ");
    const request = new NextRequest("https://app.test/admin", { headers: { cookie: cookieHeader } });
    await proxy(request, { fetch: transport.fetch });
    // The request's cookie view — what handlers downstream read — holds
    // the unchunked name with an empty value plus the chunks, exactly the
    // trap of finding 25.
    const view = request.cookies.getAll().map(({ name }) => name);
    assert.ok(view.some((name) => name === STORAGE_KEY), "the unchunked name vanished from the view");
    assert.ok(view.some((name) => /-auth-token\.\d+$/.test(name)), "no chunks in the view");
    const adapter = {
      getAll: () => request.cookies.getAll().map(({ name, value }) => ({ name, value })),
      setAll: () => undefined,
    };
    const session = await readSession(adapter, { fetch: recordedFetch(withJwks(() => jsonResponse(200, {}))).fetch });
    assert.ok(session !== null, "the refreshed chunked session does not read from the request view");
    assert.equal(session.accessToken, bigToken);
  } finally {
    restore();
  }
});

test("the proxy answers 503 when a Supabase setting is missing or malformed — never a throw", async () => {
  const restore = quietConsole();
  try {
    setSupabaseEnv();
    for (const broken of ["unset", "malformed"]) {
      const previousUrl = process.env.PORTAL_SUPABASE_URL;
      const previousKey = process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
      if (broken === "unset") {
        delete process.env.PORTAL_SUPABASE_URL;
        delete process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
      } else {
        process.env.PORTAL_SUPABASE_URL = "http://pytest-project.supabase.co";
      }
      for (const path of ["/admin", "/api/v1/auth/me"]) {
        const request = new NextRequest(`https://app.test${path}`);
        const response = await proxy(request, { fetch: recordedFetch(() => jsonResponse(200, {})).fetch });
        assert.equal(response.status, 503, `${broken} ${path}: not a 503`);
        if (path.startsWith("/api/")) {
          const body = (await response.json()) as { error?: { code?: string } };
          assert.equal(body.error?.code, "service_unavailable", "the API answer is not in the one error shape");
        } else {
          assert.ok((response.headers.get("cache-control") ?? "").includes("no-store"));
        }
      }
      if (broken === "unset") {
        if (previousUrl !== undefined) process.env.PORTAL_SUPABASE_URL = previousUrl;
        if (previousKey !== undefined) process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY = previousKey;
      } else {
        process.env.PORTAL_SUPABASE_URL = previousUrl;
      }
      setSupabaseEnv();
    }
  } finally {
    restore();
  }
});

test("crafted or corrupt session cookies are no session, with zero provider calls", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const shapes = [
      "aaaa.bbbb.cccc", // three parts, none of them JSON
      "eyJh.eyJi.c2ln", // base64url-looking parts that decode to nothing usable
      `e30.${Buffer.from("42", "utf8").toString("base64url")}.c2ln`, // middle part is JSON but not an object
      [
        Buffer.from(JSON.stringify({ alg: "RS256", typ: "JWT", kid: "11111111-2222-4333-8444-555555555555" })).toString("base64url"),
        Buffer.from("not json at all", "utf8").toString("base64url"), // header passes, payload is garbage: getClaims itself throws
        "c2ln",
      ].join("."),
    ];
    for (const accessToken of shapes) {
      const store = makeCookieStore();
      plantSession(store, { accessToken });
      const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
      const session = await readSession(store.adapter, { fetch: transport.fetch });
      assert.equal(session, null, `${accessToken.slice(0, 12)}… read as a session`);
      assert.equal(transport.calls.length, 0, `a provider call was made for ${accessToken.slice(0, 12)}…`);
    }
  } finally {
    restore();
  }
});

test("a token the project cannot verify locally is refused before the provider is asked", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    // No asymmetric algorithm, or no key id: the library would fall back
    // to provider calls; the reader refuses first.
    const hsToken = [
      Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString("base64url"),
      Buffer.from(JSON.stringify({ sub: "11111111-1111-4111-8111-111111111111", exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url"),
      "c2ln",
    ].join(".");
    const noKidToken = [
      Buffer.from(JSON.stringify({ alg: "RS256", typ: "JWT" })).toString("base64url"),
      Buffer.from(JSON.stringify({ sub: "11111111-1111-4111-8111-111111111111", exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url"),
      "c2ln",
    ].join(".");
    for (const accessToken of [hsToken, noKidToken]) {
      const store = makeCookieStore();
      plantSession(store, { accessToken });
      const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
      assert.equal(await readSession(store.adapter, { fetch: transport.fetch }), null);
      assert.equal(transport.calls.length, 0, "the provider was asked about a locally unverifiable token");
    }
  } finally {
    restore();
  }
});

test("a key set answering 404 is an outage, not 'no session'", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    const unknownKid = await signedAccessToken({ kid: "00000000-0000-4000-8000-000000000002" });
    plantSession(store, { accessToken: unknownKid });
    const transport = recordedFetch((url: URL) => {
      if (url.pathname === "/auth/v1/.well-known/jwks.json") {
        return jsonResponse(404, { error: "no keys here" });
      }
      return jsonResponse(200, { ok: true });
    });
    await assert.rejects(
      readSession(store.adapter, { fetch: transport.fetch }),
      (error: unknown) => error instanceof SessionUnverifiableError,
      "a 404 from the key set was treated as a session verdict",
    );
  } finally {
    restore();
  }
});

test("the proxy recovers from a crafted cookie: no 500, and the cookie is cleared", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    for (const path of ["/login", "/api/v1/auth/me"]) {
      const request = new NextRequest(`https://app.test${path}`, {
        headers: { cookie: `${STORAGE_KEY}=base64-${Buffer.from(JSON.stringify({ access_token: "aaaa.bbbb.cccc", token_type: "bearer", expires_in: 3600, expires_at: Math.floor(Date.now() / 1000) + 3600, refresh_token: "r", user: {} }), "utf8").toString("base64url")}` },
      });
      const response = await proxy(request, { fetch: recordedFetch(withJwks(() => jsonResponse(200, {}))).fetch });
      assert.notEqual(response.status, 500, `${path}: a crafted cookie is a 500`);
      const cleared = response.headers.getSetCookie().some((line) => line.startsWith(`${STORAGE_KEY}=`) && /max-age=0/i.test(line));
      assert.ok(cleared, `${path}: the poisoned session cookie was not cleared`);
    }
  } finally {
    restore();
  }
});

test("an emptied cookie handed over as { name } behaves exactly as an empty value", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const { hasSessionCookie } = await import("../src/lib/auth/session");
    // Presence: an emptied name is no session cookie; a chunk is.
    assert.equal(hasSessionCookie([{ name: STORAGE_KEY, value: undefined }]), false, "an emptied name counts as a session");
    assert.equal(hasSessionCookie([{ name: `${STORAGE_KEY}.0`, value: undefined }]), true, "a chunk does not count");
    assert.equal(hasSessionCookie([{ name: STORAGE_KEY, value: "" }]), false);

    // Reading: { name } plus valid chunks reads the session; { name }
    // alone is no session; neither throws.
    const bigToken = await signedAccessToken({ padding: 4000 });
    const chunks = chunkedCookiesFor(bigToken);
    assert.ok(chunks.length >= 2, "the fixture did not chunk");
    const chunked = [{ name: STORAGE_KEY, value: undefined }, ...chunks];
    const chunkAdapter = { getAll: () => chunked, setAll: () => undefined };
    const session = await readSession(chunkAdapter, { fetch: recordedFetch(withJwks(() => jsonResponse(200, {}))).fetch });
    assert.ok(session !== null, "a chunked session with an undefined-valued unchunked name did not read");
    assert.equal(session.accessToken, bigToken);

    const alone = { getAll: () => [{ name: STORAGE_KEY, value: undefined }], setAll: () => undefined };
    assert.equal(await readSession(alone, { fetch: recordedFetch(() => jsonResponse(200, {})).fetch }), null, "an emptied name alone read as a session");
  } finally {
    restore();
  }
});

test("the proxy's request view after a chunked refresh, in the page-render shape, still reads", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const bigToken = await signedAccessToken({ padding: 4000 });
    const store = makeCookieStore();
    await plantVerifiedSession(store, { expiresIn: -60 });
    const transport = recordedFetch(withJwks(supabaseAuthHandler({
      refresh: () => jsonResponse(200, {
        access_token: bigToken,
        token_type: "bearer",
        expires_in: 3600,
        refresh_token: "refresh-big",
        user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
      }),
    })));
    const cookieHeader = [...store.jar].map(([name, value]) => `${name}=${value}`).join("; ");
    const request = new NextRequest("https://app.test/admin", { headers: { cookie: cookieHeader } });
    await proxy(request, { fetch: transport.fetch });
    // Hand the request's view to a page the way the application does:
    // only the value the proxy EMPTIED arrives as undefined; the chunks
    // it wrote carry their real values.
    const view = request.cookies.getAll().map(({ name, value }) => ({
      name,
      value: name === STORAGE_KEY ? undefined : value,
    }));
    assert.ok(view.some(({ name }) => name === STORAGE_KEY), "the unchunked name vanished from the view");
    assert.ok(view.filter(({ name }) => /-auth-token\.\d+$/.test(name)).length >= 2, "no chunks in the view");
    const adapter = { getAll: () => view, setAll: () => undefined };
    const session = await readSession(adapter, { fetch: recordedFetch(withJwks(() => jsonResponse(200, {}))).fetch });
    assert.ok(session !== null, "the page-render shape of a refreshed chunked session does not read");
    assert.equal(session.accessToken, bigToken);
  } finally {
    restore();
  }
});

test("a forged key id the provider refuses is no session, not an outage", async () => {
  setSupabaseEnv();
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    // A kid the project does not publish: the key set arrives fine but
    // cannot answer it, so the library asks the user endpoint, and the
    // provider's 401 is a refusal of the token.
    const forgedKid = await signedAccessToken({ kid: "00000000-0000-4000-8000-000000000003" });
    plantSession(store, { accessToken: forgedKid });
    const transport = recordedFetch((url: URL) => {
      if (url.pathname === "/auth/v1/.well-known/jwks.json") return jwksResponse();
      if (url.pathname === "/auth/v1/user") {
        return jsonResponse(401, { code: 401, msg: "Invalid signature" });
      }
      return jsonResponse(200, { ok: true });
    });
    const session = await readSession(store.adapter, { fetch: transport.fetch });
    assert.equal(session, null, "a token the provider refused was not 'no session'");
    await assert.doesNotReject(readSession(store.adapter, { fetch: transport.fetch }));
  } finally {
    restore();
  }
});

test("the proxy matcher covers pages and the bridge, excluding only static assets", () => {
  // Next requires the matcher as a static literal in src/proxy.ts, so this
  // test reads it from the file — the one place it can drift from.
  const proxySource = readFileSync(join(SRC, "proxy.ts"), "utf8");
  const matcher = proxySource.match(/matcher:\s*\[\s*"([^"]+)"/)?.[1] ?? "";
  assert.ok(matcher.length > 0, "no static matcher found in src/proxy.ts");
  assert.doesNotMatch(matcher, /\bapi\b/, "the matcher excludes /api — the bridge would see a stale session");
  assert.match(matcher, /_next\/static/, "the matcher does not exclude static assets");
});

test("no Supabase browser client, no browser storage, no document.cookie anywhere in src/", () => {
  for (const file of walk(SRC)) {
    const src = readFileSync(file, "utf8");
    const rel = relative(APP_ROOT, file);
    assert.ok(!src.includes("createBrowserClient"), `${rel}: the browser Supabase client is forbidden`);
    assert.ok(!src.includes("localStorage"), `${rel}: localStorage is forbidden`);
    assert.ok(!src.includes("sessionStorage"), `${rel}: sessionStorage is forbidden`);
    assert.ok(!src.includes("document.cookie"), `${rel}: document.cookie is forbidden`);
  }
});

test("a file that declares \"use client\" never imports the Supabase module or the session helpers", () => {
  for (const file of walk(SRC)) {
    const src = readFileSync(file, "utf8");
    // Comments may mention the rule; only a real directive counts.
    const code = src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:'"`])\/\/.*$/gm, "$1");
    if (!/["']use client["']/.test(code)) continue;
    const rel = relative(APP_ROOT, file);
    for (const line of code.split("\n")) {
      const m = line.match(/from\s+["']([^"']+)["']/);
      if (!m) continue;
      const spec = m[1] ?? "";
      assert.ok(
        !spec.includes("lib/supabase") && !spec.includes("lib/auth") && !spec.includes("@supabase/"),
        `${rel}: a client component imports server session code (${spec})`,
      );
    }
  }
});

test("cookies are written only through the Supabase adapters and the proxy", () => {
  const adapterDir = join(SRC, "lib", "supabase");
  const proxyFile = join(SRC, "proxy.ts");
  for (const file of walk(SRC)) {
    if (file.startsWith(`${adapterDir}/`) || file === proxyFile) continue;
    const src = readFileSync(file, "utf8");
    const rel = relative(APP_ROOT, file);
    assert.ok(!/\.cookies\.set\(|cookieStore\.set\(/.test(src), `${rel}: writes cookies outside the Supabase adapters`);
    assert.ok(!src.includes("Set-Cookie"), `${rel}: builds a Set-Cookie header outside the adapters`);
  }
});
