// WO-08 AC-3 — the bridge: forwards to the backend, attaches the session,
// streams the body through, and is never an open proxy.
//
// Contract:
//   - an allowed path and method is forwarded to PORTAL_API_BASE_URL with
//     the server-side access token attached, its status and headers through
//   - `..`, encoded dots, encoded or double slashes, backslashes, an
//     absolute URL as the path, an unknown path, a method outside the
//     allowlist: each answers 404 and the upstream fetch was never called
//   - the inbound Cookie and Authorization never cross; every inbound
//     X-Portal-* is dropped; the Host never reaches the backend
//   - the client address Vercel vouches for crosses (with the bridge
//     secret) only when the secret is set
//   - no session: 401 in the backend's error shape, no upstream request;
//     a revoked session: 401, never a 500
//   - the body streams through chunk by chunk; a disconnect cancels the
//     upstream request
//   - the backend unreachable: 503 in the same error shape
//   - the allowlist is data in one file: adding a route is one line

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import {
  STORAGE_KEY,
  VERIFIER_KEY,
  makeCookieStore,
  plantVerifiedSession,
  recordedFetch,
  jsonResponse,
  supabaseAuthHandler,
  setSupabaseEnv,
  quietConsole,
  withJwks,
  signedAccessToken,
  plantSession,
  backendCalls,
} from "./wo08_helpers";
import { bridgeRequest, type BridgeCall } from "../src/lib/api/bridge";
import { getDictionary } from "../src/i18n";
import { BRIDGE_ALLOWLIST, BRIDGE_PASSTHROUGH_RESPONSE_HEADERS, allowlistMatches } from "../src/lib/api/bridge-allowlist";

const BASE_URL = "https://backend.test";

/** Set the bridge environment for a test. */
function setBridgeEnv(secret?: string): void {
  setSupabaseEnv();
  process.env.PORTAL_API_BASE_URL = BASE_URL;
  process.env.PORTAL_APP_ORIGIN = "https://app.test";
  if (secret === undefined) delete process.env.PORTAL_BRIDGE_SECRET;
  else process.env.PORTAL_BRIDGE_SECRET = secret;
}

/** A GET call for an allowed path, with a live session planted. */
function allowedCall(segments: string[], init: Partial<BridgeCall> = {}): BridgeCall {
  return {
    method: "GET",
    segments,
    rawPathname: `/api/${segments.join("/")}`,
    search: "",
    headers: new Headers(),
    body: null,
    ...init,
  };
}

async function sessionDeps(secret?: string): Promise<{ adapter: ReturnType<typeof makeCookieStore>["adapter"]; token: string }> {
  const store = makeCookieStore();
  const token = await plantVerifiedSession(store);
  setBridgeEnv(secret);
  return { adapter: store.adapter, token };
}

test("an allowed GET is forwarded with the session's access token and passes the answer through", async () => {
  const restore = quietConsole();
  try {
    const { adapter, token } = await sessionDeps();
    const transport = recordedFetch(withJwks(() =>
      jsonResponse(200, { id: "me", ok: true }, { "X-Request-Id": "req-backend-1" })));
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter, fetch: transport.fetch });
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("X-Request-Id"), "req-backend-1", "the backend's request id did not pass through");
    assert.equal(response.headers.get("content-type"), "application/json");
    const body = (await response.json()) as { ok: boolean };
    assert.equal(body.ok, true);
    const upstream = backendCalls(transport);
    assert.equal(upstream.length, 1, `expected one upstream call, got ${upstream.length}`);
    const call = upstream[0];
    assert.ok(call);
    assert.equal(call.url, `${BASE_URL}/api/v1/auth/me`);
    const headers = new Headers(call.init.headers);
    assert.equal(headers.get("authorization"), `Bearer ${token}`, "the session access token was not attached");
  } finally {
    restore();
  }
});

test("the method and the body cross; the query string crosses", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const transport = recordedFetch(withJwks(() => jsonResponse(201, { created: true })));
    const response = await bridgeRequest(
      allowedCall(["v1", "admin", "projects"], {
        method: "POST",
        rawPathname: "/api/v1/admin/projects",
        search: "?include=clients",
        body: new ReadableStream<Uint8Array>({
          start: (controller) => {
            controller.enqueue(new TextEncoder().encode('{"name":"Acme"}'));
            controller.close();
          },
        }),
        headers: new Headers({ "content-type": "application/json", origin: "https://app.test" }),
      }),
      { adapter, fetch: transport.fetch },
    );
    assert.equal(response.status, 201);
    const call = transport.calls[0];
    assert.ok(call);
    assert.equal(call.url, `${BASE_URL}/api/v1/admin/projects?include=clients`);
    assert.equal(call.init.method, "POST");
    assert.equal(new Headers(call.init.headers).get("content-type"), "application/json");
    const sent = await new Response(call.init.body as ReadableStream<Uint8Array>).text();
    assert.equal(sent, '{"name":"Acme"}');
  } finally {
    restore();
  }
});

test("every traversal and smuggling shape answers 404 with no upstream call", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const attacks: BridgeCall[] = [
      allowedCall([".."], { rawPathname: "/api/.." }),
      allowedCall(["..", "health"], { rawPathname: "/api/../health" }),
      allowedCall(["%2e%2e%2fadmin"], { rawPathname: "/api/%2e%2e%2fadmin" }),
      allowedCall(["a%2fb"], { rawPathname: "/api/a%2fb" }),
      allowedCall(["v1", "auth", "me", ""], { rawPathname: "/api/v1/auth/me/" }),
      allowedCall(["v1", "", "me"], { rawPathname: "/api/v1//me" }),
      allowedCall(["\\evil.example"], { rawPathname: "/api/\\evil.example" }),
      allowedCall(["%5cevil.example"], { rawPathname: "/api/%5cevil.example" }),
      allowedCall(["https:", "evil.example", "x"], { rawPathname: "/api/https://evil.example/x" }),
      allowedCall(["v1", "auth", "me", "..", "secret"], { rawPathname: "/api/v1/auth/me/../secret" }),
      allowedCall(["."], { rawPathname: "/api/." }),
      allowedCall(["v1%00", "me"], { rawPathname: "/api/v1%00/me" }),
    ];
    for (const call of attacks) {
      const response = await bridgeRequest(call, { adapter, fetch: transport.fetch });
      assert.equal(response.status, 404, `${call.rawPathname} did not answer 404`);
      const body = (await response.json()) as { error?: { code?: string } };
      assert.equal(body.error?.code, "not_found", `${call.rawPathname}: not the backend error shape`);
    }
    assert.equal(transport.calls.length, 0, "an upstream request was made for a refused path");
  } finally {
    restore();
  }
});

test("an unknown path or a method outside the allowlist answers 404 with no upstream call", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const refused: BridgeCall[] = [
      allowedCall(["admin", "clients"]), // missing the v1 prefix
      allowedCall(["v1", "admin", "secretary"]),
      allowedCall(["v1", "auth", "me"], { method: "DELETE" }),
      allowedCall(["v1", "projects"], { method: "POST" }),
      allowedCall(["v1", "admin", "projects", "abc", "invitations", "def", "resend"]),
    ];
    for (const call of refused) {
      const response = await bridgeRequest(call, { adapter, fetch: transport.fetch });
      assert.equal(response.status, 404, `${call.method} ${call.rawPathname} did not answer 404`);
    }
    assert.equal(transport.calls.length, 0, "an upstream request was made for a non-allowlisted route");
  } finally {
    restore();
  }
});

test("the inbound cookie, authorization, host and X-Portal-* never reach the backend", async () => {
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    const token = await plantVerifiedSession(store);
    store.jar.set(VERIFIER_KEY, "leftover-verifier");
    setBridgeEnv();
    const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const response = await bridgeRequest(
      allowedCall(["v1", "auth", "me"], {
        headers: new Headers({
          host: "evil.example",
          cookie: `${STORAGE_KEY}=stolen-session; other=1`,
          authorization: "Bearer attacker-token",
          "x-portal-client-address": "6.6.6.6",
          "x-portal-bridge-secret": "guessed",
          "x-portal-anything": "1",
        }),
      }),
      { adapter: store.adapter, fetch: transport.fetch },
    );
    assert.equal(response.status, 200);
    const headers = new Headers(transport.calls[0]?.init.headers);
    assert.equal(headers.get("authorization"), `Bearer ${token}`, "the inbound Authorization crossed");
    assert.equal(headers.get("cookie"), null, "the session cookie crossed the bridge");
    assert.equal(headers.get("host"), null, "the inbound Host reached the backend");
    assert.equal(headers.get("x-portal-client-address"), null, "an inbound X-Portal-Client-Address crossed");
    assert.equal(headers.get("x-portal-bridge-secret"), null, "an inbound X-Portal-Bridge-Secret crossed");
    assert.equal(headers.get("x-portal-anything"), null, "an inbound X-Portal-* crossed");
  } finally {
    restore();
  }
});

test("the address Vercel vouches for crosses with the secret; without the secret, neither does", async () => {
  const restore = quietConsole();
  try {
    // With the secret set, whichever vouching header the client carried crosses.
    for (const header of ["x-vercel-forwarded-for", "x-forwarded-for", "x-real-ip"]) {
      const { adapter } = await sessionDeps("bridge-secret-1");
      const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
      await bridgeRequest(
        allowedCall(["v1", "auth", "me"], { headers: new Headers({ [header]: "203.0.113.9" }) }),
        { adapter, fetch: transport.fetch },
      );
      const headers = new Headers(transport.calls[0]?.init.headers);
      assert.equal(headers.get("x-portal-client-address"), "203.0.113.9", `${header}: the vouched address did not cross`);
      assert.equal(headers.get("x-portal-bridge-secret"), "bridge-secret-1", `${header}: the bridge secret did not cross`);
    }
    // Without the secret, no address and no secret header.
    {
      const { adapter } = await sessionDeps(undefined);
      const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
      await bridgeRequest(
        allowedCall(["v1", "auth", "me"], { headers: new Headers({ "x-vercel-forwarded-for": "203.0.113.9" }) }),
        { adapter, fetch: transport.fetch },
      );
      const headers = new Headers(transport.calls[0]?.init.headers);
      assert.equal(headers.get("x-portal-client-address"), null, "an address crossed without the secret");
      assert.equal(headers.get("x-portal-bridge-secret"), null, "a secret header crossed with no secret set");
    }
  } finally {
    restore();
  }
});

test("no session through the bridge: 401 in the backend's shape, no upstream request", async () => {
  const restore = quietConsole();
  try {
    setBridgeEnv();
    const store = makeCookieStore(); // no session at all
    const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter: store.adapter, fetch: transport.fetch });
    assert.equal(response.status, 401);
    const body = (await response.json()) as { error?: { code?: string }; request_id?: string };
    assert.equal(body.error?.code, "unauthorized");
    assert.ok(body.request_id && body.request_id.length > 0, "no request id on the 401");
    assert.equal(response.headers.get("x-request-id"), body.request_id, "the response header and body disagree on the id");
    assert.equal(transport.calls.length, 0, "an upstream request was made without a session");
  } finally {
    restore();
  }
});

test("a revoked session is a 401, never a 500", async () => {
  const restore = quietConsole();
  try {
    setBridgeEnv();
    const store = makeCookieStore();
    await plantVerifiedSession(store, { refreshToken: "refresh-revoked", expiresIn: -120 });
    const transport = recordedFetch(withJwks(() => jsonResponse(400, { error: "invalid_grant" })));
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter: store.adapter, fetch: transport.fetch });
    assert.equal(response.status, 401, `a revoked session answered ${response.status}`);
    const body = (await response.json()) as { error?: { code?: string } };
    assert.equal(body.error?.code, "unauthorized");
  } finally {
    restore();
  }
});

test("the body streams through chunk by chunk and the content type is unchanged", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const encoder = new TextEncoder();
    const upstream = new ReadableStream<Uint8Array>({
      async start(controller) {
        controller.enqueue(encoder.encode("data: one\n\n"));
        await new Promise((resolve) => setTimeout(resolve, 200));
        controller.enqueue(encoder.encode("data: two\n\n"));
        await new Promise((resolve) => setTimeout(resolve, 200));
        controller.enqueue(encoder.encode("data: three\n\n"));
        controller.close();
      },
    });
    const transport = recordedFetch(withJwks(() => new Response(upstream, {
      status: 200,
      headers: { "content-type": "text/event-stream" },
    })));
    const start = Date.now();
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter, fetch: transport.fetch });
    assert.equal(response.headers.get("content-type"), "text/event-stream");
    const reader = response.body?.getReader();
    assert.ok(reader, "no body to read");
    const { value: first } = await reader.read();
    assert.equal(new TextDecoder().decode(first ?? new Uint8Array()), "data: one\n\n");
    const firstArrival = Date.now();
    assert.ok(firstArrival - start < 400, "the first chunk waited for the stream to end");
    let done = false;
    while (!done) {
      const read = await reader.read();
      done = Boolean(read.done);
    }
    assert.ok(Date.now() - firstArrival >= 380, "the later chunks did not arrive on the stream's schedule");
  } finally {
    restore();
  }
});

test("a caller that disconnects cancels the upstream request", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const caller = new AbortController();
    let upstreamAbort: AbortSignal | undefined;
    const encoder = new TextEncoder();
    const upstream = new ReadableStream<Uint8Array>({
      async start(controller) {
        controller.enqueue(encoder.encode("data: one\n\n"));
        await new Promise((resolve) => setTimeout(resolve, 200));
        controller.enqueue(encoder.encode("data: two\n\n"));
        await new Promise((resolve) => setTimeout(resolve, 5000));
        controller.enqueue(encoder.encode("data: never\n\n"));
        controller.close();
      },
    });
    const transport = recordedFetch(withJwks((_url: URL, init: RequestInit) => {
      upstreamAbort = init.signal ?? undefined;
      return new Response(upstream, { status: 200, headers: { "content-type": "text/event-stream" } });
    }));
    const response = await bridgeRequest(
      allowedCall(["v1", "auth", "me"], { signal: caller.signal }),
      { adapter, fetch: transport.fetch },
    );
    const reader = response.body?.getReader();
    assert.ok(reader);
    await reader.read(); // first chunk
    await caller.abort();
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.ok(upstreamAbort?.aborted, "the upstream request was not cancelled when the caller disconnected");
  } finally {
    restore();
  }
});

test("the backend unreachable: 503 in the one error shape", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const transport = recordedFetch(withJwks(() => {
      throw new Error("connection refused");
    }));
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter, fetch: transport.fetch });
    assert.equal(response.status, 503);
    const body = (await response.json()) as { error?: { code?: string; message?: string }; request_id?: string };
    assert.equal(body.error?.code, "service_unavailable");
    assert.ok(body.request_id && body.request_id.length > 0);
  } finally {
    restore();
  }
});

test("a misconfigured Supabase setting is a 503, not 'no session'", async () => {
  const restore = quietConsole();
  try {
    setBridgeEnv();
    const previousKey = process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
    delete process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
    const store = makeCookieStore();
    await plantVerifiedSession(store); // signed in; the deployment is what is broken
    const transport = recordedFetch(() => jsonResponse(200, {}));
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter: store.adapter, fetch: transport.fetch });
    assert.equal(response.status, 503, "a misconfigured deployment answered something other than 503");
    const body = (await response.json()) as { error?: { code?: string; message?: string } };
    assert.equal(body.error?.code, "service_unavailable");
    assert.equal(body.error?.message, getDictionary("en").bridge.misconfigured);
    assert.equal(transport.calls.length, 0, "an upstream request was made with no usable session config");
    process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY = previousKey;
  } finally {
    setSupabaseEnv();
    restore();
  }
});

test("a tampered session cookie is no session: 401, and the forged token never reaches the backend", async () => {
  const restore = quietConsole();
  try {
    setBridgeEnv();
    // A garbage token: not even JWT-shaped.
    const garbage = makeCookieStore();
    plantSession(garbage, { accessToken: "FORGED-NOT-A-JWT" });
    const garbageTransport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const refused = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter: garbage.adapter, fetch: garbageTransport.fetch });
    assert.equal(refused.status, 401, "a garbage session cookie was forwarded");
    const body = (await refused.json()) as { error?: { code?: string } };
    assert.equal(body.error?.code, "unauthorized");
    assert.equal(
      garbageTransport.calls.filter((c) => !c.url.includes(".well-known/jwks")).length,
      0,
      "an upstream request carried a forged token",
    );

    // A well-formed, correctly shaped JWT signed by the wrong key.
    const otherKey = await crypto.subtle.generateKey(
      { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
      true,
      ["sign"],
    );
    const real = await signedAccessToken();
    const [header, payload] = real.split(".");
    const forgedSignature = await crypto.subtle.sign(
      "RSASSA-PKCS1-v1_5",
      otherKey.privateKey,
      new TextEncoder().encode(`${header}.${payload}`),
    );
    const forged = `${header}.${payload}.${Buffer.from(new Uint8Array(forgedSignature)).toString("base64url")}`;
    const tampered = makeCookieStore();
    plantSession(tampered, { accessToken: forged });
    const tamperedTransport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const refusedToo = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter: tampered.adapter, fetch: tamperedTransport.fetch });
    assert.equal(refusedToo.status, 401, "a wrongly signed session cookie was forwarded");
    assert.equal(
      tamperedTransport.calls.filter((c) => !c.url.includes(".well-known/jwks")).length,
      0,
      "an upstream request carried a wrongly signed token",
    );
  } finally {
    restore();
  }
});

test("content-disposition and www-authenticate pass through; set-cookie and location never do", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const transport = recordedFetch(withJwks(() => new Response(null, {
      status: 401,
      headers: {
        "content-type": "application/json",
        "content-disposition": 'attachment; filename="prd.md"',
        "www-authenticate": 'Bearer realm="portal"',
        "set-cookie": "attacker=1",
        location: "https://evil.example",
        "x-request-id": "req-h-1",
      },
    })));
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter, fetch: transport.fetch });
    assert.equal(response.headers.get("content-disposition"), 'attachment; filename="prd.md"');
    assert.equal(response.headers.get("www-authenticate"), 'Bearer realm="portal"');
    assert.equal(response.headers.get("set-cookie"), null, "a backend Set-Cookie crossed the bridge");
    assert.equal(response.headers.get("location"), null, "a backend Location crossed the bridge");
    assert.equal(response.headers.get("x-request-id"), "req-h-1");
    // The list itself lives beside the routes, as data.
    assert.deepEqual(BRIDGE_PASSTHROUGH_RESPONSE_HEADERS, [
      "content-type",
      "cache-control",
      "retry-after",
      "etag",
      "last-modified",
      "x-request-id",
      "content-disposition",
      "www-authenticate",
    ]);
  } finally {
    restore();
  }
});

test("a chunked session is forwarded: 200, not 401", async () => {
  const restore = quietConsole();
  try {
    setBridgeEnv();
    const bigToken = await signedAccessToken({ padding: 4000 });
    // The library itself writes the chunked session: refresh into it.
    const store = makeCookieStore();
    await plantVerifiedSession(store, { expiresIn: -60 });
    const warmTransport = recordedFetch(withJwks(supabaseAuthHandler({
      refresh: () => jsonResponse(200, {
        access_token: bigToken,
        token_type: "bearer",
        expires_in: 3600,
        refresh_token: "refresh-big",
        user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
      }),
    })));
    const { refreshSession } = await import("../src/lib/auth/proxy-session");
    await refreshSession(store.adapter, { fetch: warmTransport.fetch });
    assert.ok([...store.jar].some(([name]) => /-auth-token\.\d+$/.test(name)), "fixture did not chunk");

    const transport = recordedFetch(withJwks(() => jsonResponse(200, { id: "me" })));
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter: store.adapter, fetch: transport.fetch });
    assert.equal(response.status, 200, "a chunked session was refused");
    assert.equal(new Headers(backendCalls(transport)[0]?.init.headers).get("authorization"), `Bearer ${bigToken}`);
  } finally {
    restore();
  }
});

test("a hostile raw pathname with clean decoded segments is refused", async () => {
  const restore = quietConsole();
  try {
    const { adapter } = await sessionDeps();
    const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    // Decoded segments spell an allowed route; the raw pathname carries
    // encoded separators. Only the raw loop catches this shape.
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"], { rawPathname: "/api/v1%2fauth%2fme" }), { adapter, fetch: transport.fetch });
    assert.equal(response.status, 404, "an encoded raw pathname was forwarded");
    assert.equal(backendCalls(transport).length, 0, "an upstream request was made");
  } finally {
    restore();
  }
});

test("a key-set outage is a 503, not 'no session'", async () => {
  const restore = quietConsole();
  try {
    setBridgeEnv();
    const store = makeCookieStore();
    // A kid the cached key set cannot answer: the library must fetch —
    // deterministically, whatever earlier tests warmed.
    const unknownKid = await signedAccessToken({ kid: "00000000-0000-4000-8000-000000000000" });
    plantSession(store, { accessToken: unknownKid });
    // The key-set endpoint fails; everything else would work.
    const transport = recordedFetch((url: URL) => {
      if (url.pathname === "/auth/v1/.well-known/jwks.json") {
        return jsonResponse(500, { error: "keyset down" });
      }
      return jsonResponse(200, { ok: true });
    });
    const response = await bridgeRequest(allowedCall(["v1", "auth", "me"]), { adapter: store.adapter, fetch: transport.fetch });
    assert.equal(response.status, 503, "a key-set outage answered something other than 503");
    const body = (await response.json()) as { error?: { code?: string } };
    assert.equal(body.error?.code, "service_unavailable");
    assert.equal(backendCalls(transport).length, 0, "an upstream request was made while the session could not be verified");
  } finally {
    restore();
  }
});

test("the allowlist is typed data in one file, and the test names every route", () => {
  const file = join(import.meta.dirname, "..", "src", "lib", "api", "bridge-allowlist.ts");
  const source = readFileSync(file, "utf8");
  assert.match(source, /BRIDGE_ALLOWLIST/, "bridge-allowlist.ts does not export the table");
  assert.doesNotMatch(source, /fetch\(/, "the allowlist file must make no calls");
  // The whole table, named here: adding a route is one line in the
  // allowlist and one line here, and removing or changing one is caught.
  assert.deepEqual(BRIDGE_ALLOWLIST, [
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
    // WO-10: the invitation page calls these. The preview is the one
    // anonymous route — it happens before any sign-in — and it carries
    // the marker that says so; the other two need a session. The address
    // route is deliberately absent: it never goes through the bridge.
    { method: "POST", segments: ["v1", "invitations", "preview"], anonymous: true },
    { method: "POST", segments: ["v1", "invitations", "accept"] },
    { method: "POST", segments: ["v1", "consents"] },
  ]);
  assert.equal(allowlistMatches("GET", ["v1", "auth", "me"]), true);
  assert.equal(allowlistMatches("GET", ["v1", "admin", "projects", "11111111-1111-4111-8111-111111111111"]), true);
  assert.equal(allowlistMatches("POST", ["v1", "admin", "projects", "id-1", "invitations", "id-2", "revoke"]), true);
  assert.equal(allowlistMatches("POST", ["v1", "invitations", "preview"]), true);
  assert.equal(allowlistMatches("POST", ["v1", "invitations", "address"]), false, "the address route must never be bridged");
  assert.equal(allowlistMatches("GET", ["v1", "invitations", "preview"]), false);
  assert.equal(allowlistMatches("PUT", ["v1", "auth", "me"]), false);
});
