// WO-10 AC-2 — sign-in by an emailed one-time code, for the invited
// address alone.
//
// Contract:
//   - the page sends only the invitation token; a body carrying an email
//     is refused, and the origin check runs before anything else
//   - the provider is called only after the address route answered 200,
//     and only for that address; `shouldCreateUser` is written out
//   - the emailed link lands on this origin's `/auth/callback` and
//     carries no portal credential
//   - the address never reaches the browser: not in a body, not in a
//     cookie the page can use, not in a log line
//   - the provider's 60-second resend limit is honoured and a
//     rate-limit answer carries the waiting time; everything else the
//     provider refuses is one uniform answer; a wrong or expired code is
//     one generic message
//   - the address endpoint is not in the bridge's allowlist, and the
//     bridge serves an anonymous caller the preview and nothing else
//   - the emailed link brings the client back to the invitation: an
//     http-only cookie carries it, never the link
//   - the server-side address call is a constant path with the token in
//     the body, bounded by a timeout, sending what the bridge sends

import { test } from "node:test";
import assert from "node:assert/strict";
import * as React from "react";

import {
  VERIFIER_KEY,
  STORAGE_KEY,
  plantVerifiedSession,
  quietConsole,
  sessionJson,
  storedSession,
  supabaseAuthHandler,
} from "./wo08_helpers";
import {
  createApp,
  load,
  callsTo,
  pageText,
  renderUi,
  click,
  buttonByText,
  setInputValue,
  submitForm,
  settle,
  providerError,
  resendTooSoon,
  jsonResponse,
  recordedFetch,
  makeCookieStore,
  setAppEnv,
  APP_ORIGIN,
  BACKEND_ORIGIN,
  TOKEN,
  INVITED_EMAIL,
  PROJECT_ID,
  type TestApp,
} from "./wo10_helpers";
import type { BridgeCall } from "../src/lib/api/bridge";

const ADDRESS_UPSTREAM = "/api/v1/invitations/address";
const OTP_UPSTREAM = "/auth/v1/otp";
const VERIFY_UPSTREAM = "/auth/v1/verify";
const CODE_PATH = "/api/auth/invitation-code";
const VERIFY_PATH = "/api/auth/invitation-verify";
const CODE = "123456";
const ERROR_PAGE = "/auth/callback/error";

/** The route cores, loaded inside each test (red first). */
async function routes(): Promise<
  typeof import("../src/lib/auth/invitation-sign-in")
> {
  return load<typeof import("../src/lib/auth/invitation-sign-in")>("../src/lib/auth/invitation-sign-in", "WO-10 AC-2: the sign-in route cores");
}

/** The route input a same-origin browser request carries. */
function browserInput(app: TestApp, body: unknown, origin: string | null = APP_ORIGIN) {
  return { origin, body, headers: new Headers(), fetch: app.upstream };
}

/** One JSON error body's code and message. */
async function errorOf(response: Response): Promise<{ code: string; message: string }> {
  const body = (await response.clone().json()) as { error: { code: string; message: string } };
  return body.error;
}

/** A bridged call as the route handler sees one. */
function bridgeCall(method: string, segments: string[], body?: unknown): BridgeCall {
  const text = body === undefined ? "" : JSON.stringify(body);
  return {
    method,
    segments,
    rawPathname: `/api/${segments.join("/")}`,
    search: "",
    headers: new Headers(method === "GET" ? {} : { origin: APP_ORIGIN, "content-type": "application/json" }),
    body: text === "" ? null : new Response(text).body,
  };
}

/** Every cookie write of one name, flattened. */
function writesOf(store: ReturnType<typeof makeCookieStore>, name: string) {
  return store.writes.flat().filter((write) => write.name === name);
}

/** Run `run` with the console captured, and return what it printed. */
async function withConsole<T>(run: () => Promise<T>): Promise<{ value: T; printed: string }> {
  const original = { log: console.log, error: console.error, warn: console.warn, info: console.info, debug: console.debug };
  let printed = "";
  const capture =
    (...parts: unknown[]): void => {
      printed += `${parts.map((part) => (typeof part === "string" ? part : JSON.stringify(part))).join(" ")}\n`;
    };
  console.log = capture;
  console.error = capture;
  console.warn = capture;
  console.info = capture;
  console.debug = capture;
  try {
    return { value: await run(), printed };
  } finally {
    console.log = original.log;
    console.error = original.error;
    console.warn = original.warn;
    console.info = original.info;
    console.debug = original.debug;
  }
}

// ------------------------------------------------------------ the bridge

test("the bridge serves an anonymous caller the preview and nothing else", async () => {
  const restoreConsole = quietConsole();
  const app = createApp();
  try {
    const { BRIDGE_ALLOWLIST, allowlistMatches } = await import("../src/lib/api/bridge-allowlist");
    const { bridgeRequest } = await import("../src/lib/api/bridge");

    // The anonymous marker sits on exactly one entry: the preview.
    const anonymous = BRIDGE_ALLOWLIST.filter((entry) => entry.anonymous === true);
    assert.deepEqual(
      anonymous.map((entry) => [entry.method, ...entry.segments]),
      [["POST", "v1", "invitations", "preview"]],
      "the anonymous marker is not on the preview alone",
    );
    // And it is the only shape the marker takes.
    for (const entry of BRIDGE_ALLOWLIST) {
      assert.ok(entry.anonymous === undefined || entry.anonymous === true, "an entry carries a truthy non-literal anonymous flag");
    }

    // An anonymous preview is forwarded, with no token attached.
    const forwarded = await bridgeRequest(
      bridgeCall("POST", ["v1", "invitations", "preview"], { token: TOKEN }),
      { adapter: app.store.adapter, fetch: app.upstream },
    );
    assert.equal(forwarded.status, 200, "an anonymous caller could not reach the preview");
    assert.equal(app.backendCalls.length, 1);
    assert.equal(app.backendCalls[0]?.headers.get("authorization"), null, "the anonymous preview carried a token");
    assert.equal(app.backendCalls[0]?.path, "/api/v1/invitations/preview");

    // Every other entry refuses a caller without a session, before any
    // upstream request.
    for (const entry of BRIDGE_ALLOWLIST) {
      if (entry.anonymous === true) continue;
      const segments = entry.segments.map((segment) => (segment === ":id" ? PROJECT_ID : segment));
      const refused = await bridgeRequest(bridgeCall(entry.method, segments, entry.method === "GET" ? undefined : {}), {
        adapter: app.store.adapter,
        fetch: app.upstream,
      });
      assert.equal(refused.status, 401, `${entry.method} ${segments.join("/")} answered a caller without a session`);
      assert.equal((await errorOf(refused)).code, "unauthorized");
    }
    assert.equal(app.backendCalls.length, 1, "a route other than the preview reached the backend without a session");

    // With a session, accept and consents are ordinary entries.
    await plantVerifiedSession(app.store);
    const accepted = await bridgeRequest(bridgeCall("POST", ["v1", "invitations", "accept"], { token: TOKEN }), {
      adapter: app.store.adapter,
      fetch: app.upstream,
    });
    assert.equal(accepted.status, 200, "accept is not forwarded to a signed-in caller");
    const consent = await bridgeRequest(bridgeCall("POST", ["v1", "consents"], { project_id: PROJECT_ID, notice_version: 1 }), {
      adapter: app.store.adapter,
      fetch: app.upstream,
    });
    assert.equal(consent.status, 201, "consents is not forwarded to a signed-in caller");

    // The address route is not in the allowlist, signed in or not.
    assert.equal(allowlistMatches("POST", ["v1", "invitations", "address"]), false, "the address route is in the bridge's allowlist");
    const before = app.backendCalls.length;
    const refusedAddress = await bridgeRequest(bridgeCall("POST", ["v1", "invitations", "address"], { token: TOKEN }), {
      adapter: app.store.adapter,
      fetch: app.upstream,
    });
    assert.equal(refusedAddress.status, 404, "the bridge forwarded the address route");
    assert.equal((await errorOf(refusedAddress)).code, "not_found");
    assert.equal(app.backendCalls.length, before, "the address route reached the backend through the bridge");
    assert.equal(callsTo(app.backendCalls, ADDRESS_UPSTREAM).length, 0);
  } finally {
    app.restore();
    restoreConsole();
  }
});

// ------------------------------------------------------ request the code

test("a request-code body carrying an email is refused, as is every body but { token }", async () => {
  const { handleInvitationCodeRoute } = await routes();
  const app = createApp();
  try {
    const bodies: unknown[] = [
      { token: TOKEN, email: INVITED_EMAIL },
      { email: INVITED_EMAIL },
      {},
      { token: 123 },
      { token: null },
      { token: "short" },
      { token: `${TOKEN}${TOKEN}` },
      { token: TOKEN, code: CODE },
      { token: TOKEN, surprise: 1 },
      undefined,
      [TOKEN],
    ];
    for (const body of bodies) {
      const response = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, body));
      assert.equal(response.status, 422, `body ${JSON.stringify(body)} answered ${response.status}`);
      assert.equal((await errorOf(response)).code, "validation_error");
    }
    assert.equal(app.upstreamCalls.length, 0, "an invalid body reached the backend or the provider");

    const honest = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }));
    assert.equal(honest.status, 200, `the token alone answered ${honest.status}`);
    assert.deepEqual(await honest.json(), { ok: true }, "the answer carries more than ok");
  } finally {
    app.restore();
  }
});

test("the origin check runs before anything else on both routes", async () => {
  const { handleInvitationCodeRoute, handleInvitationVerifyRoute } = await routes();
  const app = createApp();
  try {
    for (const origin of [null, "https://evil.example", "null", ""]) {
      for (const [handle, body] of [
        [handleInvitationCodeRoute, { token: TOKEN }],
        [handleInvitationVerifyRoute, { token: TOKEN, code: CODE }],
        [handleInvitationCodeRoute, { email: INVITED_EMAIL }],
      ] as const) {
        const response = await handle(app.store.adapter, browserInput(app, body, origin));
        assert.equal(response.status, 403, `origin ${JSON.stringify(origin)} answered ${response.status}`);
        assert.equal((await errorOf(response)).code, "forbidden");
      }
    }
    assert.equal(app.upstreamCalls.length, 0, "a foreign-origin request reached the backend or the provider");
    assert.equal(app.store.writes.length, 0, "a foreign-origin request wrote a cookie");
  } finally {
    app.restore();
  }
});

test("the provider is called only after the address route answered 200, for that address alone", async () => {
  const { handleInvitationCodeRoute } = await routes();
  const restoreConsole = quietConsole();
  const app = createApp();
  try {
    const { value: response, printed } = await withConsole(() =>
      handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN })),
    );
    assert.equal(response.status, 200, await response.clone().text());
    assert.equal(response.headers.get("cache-control"), "no-store", "an answer that writes cookies may be cached");
    const text = await response.clone().text();
    assert.ok(!text.includes(INVITED_EMAIL), "the answer carries the address");
    assert.ok(!text.includes(TOKEN), "the answer carries the token");
    assert.ok(!printed.includes(INVITED_EMAIL), "a log line carries the address");
    assert.ok(!printed.includes(TOKEN), "a log line carries the token");

    // The order: the backend's address route first, the provider second.
    assert.deepEqual(
      app.upstreamCalls.map((call) => call.path),
      [ADDRESS_UPSTREAM, OTP_UPSTREAM],
      "the provider was not called exactly once, after the address route",
    );

    // The address route was asked with the token in the body and nothing else.
    const address = app.backendCalls[0];
    assert.equal(address?.method, "POST");
    assert.deepEqual(address?.body, { token: TOKEN }, "the address route was asked for more than the token");
    assert.equal(address?.headers.get("authorization"), null, "a session token was attached to the address call");
    assert.equal(address?.query.toString(), "", "the token travelled in the address call's query");

    // The provider was asked for that address alone, creating the identity.
    const otp = app.providerCalls[0];
    const sent = (otp?.body ?? {}) as Record<string, unknown>;
    assert.equal(sent.email, INVITED_EMAIL, "the provider was not asked for the invited address");
    assert.equal(sent.create_user, true, "the wire body does not create the client's identity");
    assert.equal(sent.phone, undefined);
    assert.equal(
      otp?.query.get("redirect_to"),
      `${APP_ORIGIN}/auth/callback?flow=invitation`,
      "the emailed link does not land on this origin's callback",
    );
    assert.ok(!JSON.stringify({ body: sent, query: otp?.query.toString() }).includes(TOKEN), "the provider was shown the invitation token");
    assert.deepEqual(
      Object.keys(sent).sort(),
      ["code_challenge", "code_challenge_method", "create_user", "data", "email", "gotrue_meta_security"],
      "the provider was sent a field the flow does not name",
    );
  } finally {
    app.restore();
    restoreConsole();
  }
});

test("the flag that creates the identity is written out at the call site", async () => {
  // The library's default is the same value, so no request can tell the two
  // apart: the code is read, without its comments, which name the flag too.
  const { readFileSync } = await import("node:fs");
  const { join } = await import("node:path");
  const source = readFileSync(join(import.meta.dirname, "..", "src", "lib", "auth", "invitation-sign-in.ts"), "utf8");
  const code = source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
  assert.match(code, /signInWithOtp\(\{[^;]*shouldCreateUser:\s*true/, "the client sign-in relies on the library's default instead of writing the flag out");
  assert.doesNotMatch(code, /shouldCreateUser:\s*false/, "the client sign-in refuses to create the identity");
});

test("when the address route answers anything but 200 the provider is never called, and a busy or broken portal is not called a refused invitation", async () => {
  const { handleInvitationCodeRoute, handleInvitationVerifyRoute } = await routes();
  const restoreConsole = quietConsole();
  // Only the portal's own "no such invitation" is a refusal. A limit and an
  // outage say nothing about the invitation, and each is its own answer.
  const refused = { status: 403, code: "invitation_refused", wait: null };
  const outage = { status: 503, code: "service_unavailable", wait: null };
  const busy = (wait: string | null): Answer => ({ status: 429, code: "rate_limited", wait });
  type Answer = { status: number; code: string; wait: string | null };
  const cases: Array<[string, Answer, NonNullable<Parameters<typeof createApp>[0]>["backend"]]> = [
    ["expired", refused, { address: () => jsonResponse(404, { error: { code: "not_found", message: "No such invitation." }, request_id: "r1" }) }],
    ["busy", busy("30"), { address: () => jsonResponse(429, { error: { code: "too_many_requests", message: "busy" }, request_id: "r2" }, { "Retry-After": "30" }) }],
    ["busy, no time", busy(null), { address: () => jsonResponse(429, {}) }],
    ["busy, a time that is not one", busy(null), { address: () => jsonResponse(429, {}, { "Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT" }) }],
    ["limiter down", outage, { address: () => jsonResponse(503, { error: { code: "service_unavailable", message: "down" }, request_id: "r4" }) }],
    ["broken", outage, { address: () => jsonResponse(500, { error: { code: "internal", message: "boom" }, request_id: "r3" }) }],
    ["unreachable", outage, { address: () => { throw new Error("connection refused"); } }],
    ["not JSON", outage, { address: () => new Response("<html>proxy</html>", { status: 200 }) }],
    ["no address", outage, { address: () => jsonResponse(200, {}) }],
    ["not an address", outage, { address: () => jsonResponse(200, { email: "not-an-address" }) }],
  ];
  try {
    for (const [name, expected, backend] of cases) for (const step of ["code", "verify"] as const) {
      const app = createApp({ backend });
      const response = step === "code"
        ? await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }))
        : await handleInvitationVerifyRoute(app.store.adapter, browserInput(app, { token: TOKEN, code: CODE }));
      assert.deepEqual(
        { status: response.status, code: (await errorOf(response.clone())).code, wait: response.headers.get("retry-after") },
        expected,
        `${name}, ${step}: the wrong answer`,
      );
      assert.ok(!(await response.clone().text()).includes(INVITED_EMAIL), `${name}: the refusal names the address`);
      assert.equal(app.providerCalls.length, 0, `${name}: the provider was called`);
      assert.equal(app.store.writes.length, 0, `${name}: a refusal wrote a cookie`);
      app.restore();
    }
  } finally {
    restoreConsole();
  }
});

test("a successful request leaves the invitation in an http-only cookie and a verifier for the link", async () => {
  const { handleInvitationCodeRoute } = await routes();
  const { PENDING_INVITATION_COOKIE, PENDING_INVITATION_MAX_AGE_SECONDS } = await load<typeof import("../src/lib/auth/pending-invitation")>("../src/lib/auth/pending-invitation",
    "WO-10 AC-2: the pending-invitation cookie",
  );
  const restoreConsole = quietConsole();
  const app = createApp();
  try {
    const response = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }));
    assert.equal(response.status, 200);
    const pending = writesOf(app.store, PENDING_INVITATION_COOKIE);
    assert.equal(pending.length, 1, "the code request did not write the pending invitation once");
    assert.equal(pending[0]?.value, TOKEN, "the pending cookie does not carry the invitation");
    assert.deepEqual(
      {
        httpOnly: pending[0]?.options?.httpOnly,
        secure: pending[0]?.options?.secure,
        sameSite: pending[0]?.options?.sameSite,
        path: pending[0]?.options?.path,
        maxAge: pending[0]?.options?.maxAge,
      },
      {
        httpOnly: true,
        secure: true,
        sameSite: "lax",
        path: "/",
        maxAge: PENDING_INVITATION_MAX_AGE_SECONDS,
      },
      "the pending cookie is not an http-only, secure, same-site, bounded cookie",
    );
    assert.ok(PENDING_INVITATION_COOKIE.startsWith("__Host-"), "the pending cookie can be overridden from a sibling host");
    assert.ok(PENDING_INVITATION_MAX_AGE_SECONDS > 0 && PENDING_INVITATION_MAX_AGE_SECONDS <= 86_400, "the pending cookie's life is unbounded or beyond the longest code");
    assert.ok(
      [...app.store.jar.keys()].some((name) => name.endsWith("-code-verifier")),
      "the request wrote no verifier for the emailed link",
    );
    // Every cookie the request wrote is http-only.
    for (const write of app.store.writes.flat()) {
      assert.equal(write.options?.httpOnly, true, `${write.name} is readable by a script`);
    }
  } finally {
    app.restore();
    restoreConsole();
  }
});

/** What a refused request left behind: nothing the browser would keep. */
function assertNothingKept(app: TestApp, before: Map<string, string>, name: string): void {
  assert.deepEqual([...app.store.jar], [...before], `${name}: a refusal changed the browser's cookies`);
}

test("a provider rate-limit answer becomes a 429 carrying the waiting time", async () => {
  const { handleInvitationCodeRoute, RESEND_WINDOW_SECONDS } = await routes();
  const restoreConsole = quietConsole();
  assert.equal(RESEND_WINDOW_SECONDS, 60, "the resend window is not the provider's documented default");
  try {
    // The resend window for one address: the provider names the seconds
    // left, rounded down, and the answer carries them.
    for (const [left, carried] of [[42, "43"], [59, "60"], [0, "1"]] as const) {
      const resent = createApp({ provider: { otp: () => resendTooSoon(left) } });
      const tooSoon = await handleInvitationCodeRoute(resent.store.adapter, browserInput(resent, { token: TOKEN }));
      assert.equal(tooSoon.status, 429, `answered ${tooSoon.status}`);
      assert.equal((await errorOf(tooSoon)).code, "rate_limited");
      assert.equal(tooSoon.headers.get("retry-after"), carried, "the 429 does not carry the waiting time");
      assert.ok(!(await tooSoon.text()).includes("security purposes"), "the answer carries the provider's words");
      assertNothingKept(resent, new Map(), "resend");
      assert.equal(resent.providerCalls.length, 1, "a rate-limited request was retried against the provider");
    }

    // Two limits name no time: the hourly email cap, which shares the
    // resend window's code, and too many requests from one network
    // address. The 429 says so by carrying none, rather than inventing one.
    for (const refusal of [
      () => providerError(429, "over_email_send_rate_limit", "email rate limit exceeded"),
      () => providerError(429, "over_request_rate_limit", "Request rate limit reached"),
    ]) {
      const capped = createApp({ provider: { otp: refusal } });
      const noTime = await handleInvitationCodeRoute(capped.store.adapter, browserInput(capped, { token: TOKEN }));
      assert.equal(noTime.status, 429);
      assert.equal((await errorOf(noTime)).code, "rate_limited");
      assert.equal(noTime.headers.get("retry-after"), null, "a waiting time was invented for a limit with none");
    }
  } finally {
    restoreConsole();
    setAppEnv();
  }
});

test("a refused resend leaves the first email's link working", async () => {
  const { handleInvitationCodeRoute } = await routes();
  const { handleAuthCallback } = await load<typeof import("../src/lib/auth/callback")>("../src/lib/auth/callback", "WO-10 AC-2: /auth/callback");
  const { createHash } = await import("node:crypto");
  const restoreConsole = quietConsole();
  let sent = 0;
  const app = createApp({ provider: { otp: () => ((sent += 1) === 1 ? jsonResponse(200, {}) : resendTooSoon(30)) } });
  try {
    const first = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }));
    assert.equal(first.status, 200);
    const challenge = (app.providerCalls[0]?.body as { code_challenge?: string }).code_challenge;
    assert.ok(challenge, "the first request carried no challenge");
    const before = new Map(app.store.jar);
    const second = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }));
    assert.equal(second.status, 429);
    assertNothingKept(app, before, "a refused resend");

    // The first email's link is opened: the exchange proves possession of
    // the verifier its own request was made with.
    const provider = liveExchange();
    const landed = await handleAuthCallback(app.store.adapter, { code: "auth-code-1", next: null, flow: "invitation", fetch: provider.fetch });
    assert.equal(landed.redirectTo, `/invite/${TOKEN}`);
    const exchange = provider.calls.find((call) => call.url.includes("grant_type=pkce"));
    const verifier = (JSON.parse(String(exchange?.init.body)) as { code_verifier: string }).code_verifier;
    assert.equal(createHash("sha256").update(verifier).digest("base64url"), challenge, "the refused resend burned the first link's verifier");
  } finally {
    app.restore();
    restoreConsole();
  }
});

test("everything else the provider refuses is one uniform answer, and an unreachable provider is a 503", async () => {
  const { handleInvitationCodeRoute } = await routes();
  const restoreConsole = quietConsole();
  try {
    const refusals: Array<{ status: number; error: { code: string; message: string } }> = [];
    for (const [status, code] of [
      [400, "email_address_not_authorized"],
      [403, "otp_disabled"],
      [422, "validation_failed"],
      [400, "email_address_invalid"],
    ] as const) {
      const app = createApp({ provider: { otp: () => providerError(status, code) } });
      const response = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }));
      const text = await response.clone().text();
      assert.notEqual(response.status, 200, `${code}: a refused request answered ok`);
      assert.ok(!text.includes(code), `${code}: the answer names the provider's reason`);
      assert.ok(!text.includes(INVITED_EMAIL), `${code}: the answer carries the address`);
      assertNothingKept(app, new Map(), code);
      assert.equal(app.providerCalls.length, 1);
      refusals.push({ status: response.status, error: await errorOf(response) });
      app.restore();
    }
    for (const refusal of refusals) assert.deepEqual(refusal, refusals[0], "the provider's refusals are not one answer");
    assert.equal(refusals[0]?.error.code, "code_not_sent", "a code that was never sent is called a wrong code");

    const outages: number[] = [];
    for (const provider of [
      { otp: () => providerError(500, "unexpected_failure") },
      { otp: () => providerError(503, "request_timeout") },
      { otp: (): Response => { throw new Error("connection refused"); } },
    ]) {
      const app = createApp({ provider });
      const response = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }));
      outages.push(response.status);
      assert.equal((await errorOf(response)).code, "service_unavailable", `an outage answered ${response.status}`);
      app.restore();
    }
    assert.deepEqual(outages, [503, 503, 503], "an unreachable provider is not a 503");

    // A deployment without its Supabase settings is a 503, never a 500,
    // and the provider is not reached.
    const broken = createApp();
    delete process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
    const response = await handleInvitationCodeRoute(broken.store.adapter, browserInput(broken, { token: TOKEN }));
    assert.equal(response.status, 503, "a missing setting is not a 503");
    assert.equal((await errorOf(response)).code, "service_unavailable");
    assert.equal(broken.providerCalls.length, 0);

    // A deployment without its own origin can trust no origin and has
    // nowhere for the link to land: refused at the first door, like the
    // internal sign-in route, with neither backend nor provider reached.
    const nowhere = createApp();
    delete process.env.PORTAL_APP_ORIGIN;
    const unconfigured = await handleInvitationCodeRoute(nowhere.store.adapter, browserInput(nowhere, { token: TOKEN }));
    assert.equal(unconfigured.status, 403, "a deployment without an origin accepted a request");
    assert.equal(nowhere.upstreamCalls.length, 0, "a request with nowhere to land reached the backend or the provider");
  } finally {
    restoreConsole();
    setAppEnv();
  }
});

// ------------------------------------------------------- verify the code

test("the verify body is { token, code } with six digits and nothing else", async () => {
  const { handleInvitationVerifyRoute } = await routes();
  const restoreConsole = quietConsole();
  const app = createApp();
  try {
    const bodies: unknown[] = [
      { token: TOKEN, code: "12345" },
      { token: TOKEN, code: "1234567" },
      { token: TOKEN, code: "12a456" },
      { token: TOKEN, code: " 123456" },
      { token: TOKEN, code: "123456 " },
      { token: TOKEN, code: 123456 },
      { token: TOKEN, email: INVITED_EMAIL, code: CODE },
      { token: TOKEN },
      { code: CODE },
      { email: INVITED_EMAIL, code: CODE },
      {},
    ];
    for (const body of bodies) {
      const response = await handleInvitationVerifyRoute(app.store.adapter, browserInput(app, body));
      assert.equal(response.status, 422, `body ${JSON.stringify(body)} answered ${response.status}`);
      assert.equal((await errorOf(response)).code, "validation_error");
    }
    assert.equal(app.upstreamCalls.length, 0, "an invalid body reached the backend or the provider");

    const honest = await handleInvitationVerifyRoute(app.store.adapter, browserInput(app, { token: TOKEN, code: CODE }));
    assert.equal(honest.status, 200, await honest.clone().text());
    assert.deepEqual(await honest.json(), { ok: true });
  } finally {
    app.restore();
    restoreConsole();
  }
});

test("the code is verified on the server for the address alone, and a finished sign-in leaves nothing pending", async () => {
  const { handleInvitationVerifyRoute } = await routes();
  const { PENDING_INVITATION_COOKIE } = await load<typeof import("../src/lib/auth/pending-invitation")>("../src/lib/auth/pending-invitation", "WO-10 AC-2: the pending-invitation cookie");
  const restoreConsole = quietConsole();
  const app = createApp();
  try {
    // What an earlier code request left in the browser.
    app.store.jar.set(PENDING_INVITATION_COOKIE, TOKEN);
    app.store.jar.set(VERIFIER_KEY, JSON.stringify("verifier-1"));
    app.store.jar.set(`${STORAGE_KEY}-flows-code-verifier`, JSON.stringify(["abcdef123456"]));
    app.store.jar.set(`${STORAGE_KEY}-flow-abcdef123456-code-verifier`, JSON.stringify("verifier-flow"));

    const { value: response, printed } = await withConsole(() =>
      handleInvitationVerifyRoute(app.store.adapter, browserInput(app, { token: TOKEN, code: CODE })),
    );
    assert.equal(response.status, 200, await response.clone().text());
    const text = await response.clone().text();
    assert.ok(!text.includes(INVITED_EMAIL), "the answer carries the address");
    assert.ok(!printed.includes(INVITED_EMAIL), "a log line carries the address");
    assert.equal(response.headers.get("cache-control"), "no-store", "an answer that writes a session may be cached");

    // The address route first, then the provider's verify, once each.
    assert.deepEqual(
      app.upstreamCalls.map((call) => call.path),
      [ADDRESS_UPSTREAM, VERIFY_UPSTREAM],
    );
    assert.deepEqual(app.backendCalls[0]?.body, { token: TOKEN });
    const verify = app.providerCalls[0];
    const sent = (verify?.body ?? {}) as Record<string, unknown>;
    assert.equal(sent.email, INVITED_EMAIL, "the provider verified a code for another address");
    assert.equal(sent.token, CODE, "the provider was not given the typed code");
    assert.equal(sent.type, "email");
    assert.equal(verify?.query.toString(), "", "the verify call carried a query string");
    assert.ok(!JSON.stringify(sent).includes(TOKEN), "the provider was shown the invitation token");
    assert.deepEqual(
      Object.keys(sent).sort(),
      ["email", "gotrue_meta_security", "token", "type"],
      "the provider was sent a field the flow does not name",
    );

    // The session is whole in the cookie store, verifiers are swept, and
    // the pending invitation is gone: a finished sign-in leaves nothing.
    assert.match(storedSession(app.store.jar, STORAGE_KEY), /eyJ/, "no session was stored");
    for (const name of app.store.jar.keys()) {
      assert.ok(!name.endsWith("-code-verifier"), `verifier cookie ${name} outlived the sign-in`);
    }
    assert.equal(app.store.jar.has(PENDING_INVITATION_COOKIE), false, "the pending invitation outlived the sign-in");
  } finally {
    app.restore();
    restoreConsole();
  }
});

test("a wrong or expired code is one generic message, and it is not the address route's refusal", async () => {
  const { handleInvitationVerifyRoute, handleInvitationCodeRoute } = await routes();
  const { PENDING_INVITATION_COOKIE } = await load<typeof import("../src/lib/auth/pending-invitation")>("../src/lib/auth/pending-invitation", "WO-10 AC-2: the pending-invitation cookie");
  const restoreConsole = quietConsole();
  try {
    const refusals: Array<{ status: number; error: unknown }> = [];
    for (const [status, code] of [
      [403, "otp_expired"],
      [400, "otp_disabled"],
      [401, "invalid_credentials"],
      [400, "validation_failed"],
    ] as const) {
      const app = createApp({ provider: { verify: () => providerError(status, code) } });
      app.store.jar.set(PENDING_INVITATION_COOKIE, TOKEN);
      const response = await handleInvitationVerifyRoute(app.store.adapter, browserInput(app, { token: TOKEN, code: "000000" }));
      const text = await response.clone().text();
      assert.ok(!text.includes(code), `${code}: the answer names the provider's reason`);
      assert.ok(!text.includes("fake provider"), `${code}: the answer carries the provider's message`);
      assert.equal(app.store.jar.has(STORAGE_KEY), false, `${code}: a refused code stored a session`);
      // The person may try again: the invitation stays pending, and so do
      // the verifiers the emailed link still needs.
      assert.equal(app.store.jar.has(PENDING_INVITATION_COOKIE), true, `${code}: a wrong code dropped the pending invitation`);
      assert.equal(app.providerCalls.length, 1, `${code}: a wrong code was retried`);
      refusals.push({ status: response.status, error: await errorOf(response) });
      app.restore();
    }
    for (const refusal of refusals) assert.deepEqual(refusal, refusals[0], "the wrong-code answers are not one message");

    // ...and it is not the same answer as the address route's refusal.
    const app = createApp({ backend: { address: () => jsonResponse(404, { error: { code: "not_found", message: "x" }, request_id: "r" }) } });
    const addressRefusal = await handleInvitationVerifyRoute(app.store.adapter, browserInput(app, { token: TOKEN, code: CODE }));
    assert.equal(addressRefusal.status, 403);
    assert.equal((await errorOf(addressRefusal)).code, "invitation_refused");
    assert.equal(app.providerCalls.length, 0, "a code was verified for an invitation the address route refused");
    const codeRequest = await handleInvitationCodeRoute(app.store.adapter, browserInput(app, { token: TOKEN }));
    assert.deepEqual(await errorOf(codeRequest), await errorOf(addressRefusal), "the two routes do not give one refusal for a dead invitation");
  } finally {
    restoreConsole();
  }
});

test("a provider outage while verifying is a 503, and a busy provider is a 429 without an invented time", async () => {
  const { handleInvitationVerifyRoute } = await routes();
  const restoreConsole = quietConsole();
  try {
    for (const verify of [
      (): Response => providerError(500, "unexpected_failure"),
      (): Response => { throw new Error("connection refused"); },
    ]) {
      const app = createApp({ provider: { verify } });
      const response = await handleInvitationVerifyRoute(app.store.adapter, browserInput(app, { token: TOKEN, code: CODE }));
      assert.equal(response.status, 503, `an outage answered ${response.status}`);
      assert.equal((await errorOf(response)).code, "service_unavailable");
      app.restore();
    }
    const busy = createApp({ provider: { verify: () => providerError(429, "over_request_rate_limit") } });
    const response = await handleInvitationVerifyRoute(busy.store.adapter, browserInput(busy, { token: TOKEN, code: CODE }));
    assert.equal(response.status, 429);
    assert.equal((await errorOf(response)).code, "rate_limited");
    assert.equal(response.headers.get("retry-after"), null, "a waiting time was invented for the verify limit");
  } finally {
    restoreConsole();
  }
});

// ------------------------------------------------- the server-side call

test("the server-side address call is a constant path, the token in the body, bounded, and sends what the bridge sends", async () => {
  const { readFileSync } = await import("node:fs");
  const { join } = await import("node:path");
  const { fetchInvitationAddress, INVITATION_ADDRESS_PATH, INVITATION_ADDRESS_TIMEOUT_MS } = await load<typeof import("../src/lib/api/invitation-address")>("../src/lib/api/invitation-address",
    "WO-10 AC-2: the server-side address call",
  );

  // The path is the backend's own route: read from the backend's source.
  const backend = readFileSync(join(import.meta.dirname, "..", "..", "backend", "app", "api", "v1", "invitations.py"), "utf8");
  const decorated = backend.match(/@router\.post\(\s*"\/invitations\/address"/);
  assert.ok(decorated, "the backend does not serve the address route where the frontend expects it");
  assert.equal(INVITATION_ADDRESS_PATH, "/api/v1/invitations/address");
  assert.ok(INVITATION_ADDRESS_TIMEOUT_MS > 0 && INVITATION_ADDRESS_TIMEOUT_MS <= 10_000, "the address call is not bounded by a named timeout");

  const base = { PORTAL_API_BASE_URL: BACKEND_ORIGIN };
  const transport = recordedFetch(() => jsonResponse(200, { email: INVITED_EMAIL }));
  const result = await fetchInvitationAddress({
    token: TOKEN,
    headers: new Headers({
      cookie: "sb-x-auth-token=stolen",
      authorization: "Bearer attacker",
      "x-forwarded-for": "203.0.113.9",
      "x-portal-client-address": "6.6.6.6",
      "x-portal-bridge-secret": "guessed",
    }),
    env: base,
    fetch: transport.fetch,
  });
  assert.deepEqual(result, { ok: true, email: INVITED_EMAIL });
  const call = transport.calls[0];
  assert.ok(call);
  assert.equal(call.url, `${BACKEND_ORIGIN}${INVITATION_ADDRESS_PATH}`, "the address call went anywhere but the constant path");
  assert.equal(call.init.method, "POST");
  assert.equal(String(call.init.body), JSON.stringify({ token: TOKEN }), "the address call carried more than the token");
  assert.equal(call.init.redirect, "error", "the address call follows redirects");
  assert.equal(call.init.cache, "no-store");
  const sent = new Headers(call.init.headers);
  assert.equal(sent.get("authorization"), null, "a session token was attached to the address call");
  assert.equal(sent.get("cookie"), null, "the browser's cookie crossed to the address call");
  assert.equal(sent.get("x-portal-anything"), null);
  // Without the bridge secret, no address and no secret: the bridge's rule.
  assert.equal(sent.get("x-portal-client-address"), null, "an address crossed without the secret");
  assert.equal(sent.get("x-portal-bridge-secret"), null, "the secret header crossed with no secret set");
  assert.ok(!JSON.stringify(call.url).includes(TOKEN), "the token travelled in the address call's URL");

  // With the secret, the address the platform vouches for crosses with
  // it, by the bridge's own order of preference.
  const secretCases: Array<[Record<string, string>, string | null]> = [
    [{ "x-vercel-forwarded-for": "198.51.100.4", "x-forwarded-for": "203.0.113.9", "x-real-ip": "192.0.2.7" }, "198.51.100.4"],
    [{ "x-forwarded-for": "203.0.113.9", "x-real-ip": "192.0.2.7" }, "203.0.113.9"],
    [{ "x-real-ip": "192.0.2.7" }, "192.0.2.7"],
    [{}, null],
  ];
  for (const [inbound, expected] of secretCases) {
    const withSecret = recordedFetch(() => jsonResponse(200, { email: INVITED_EMAIL }));
    await fetchInvitationAddress({
      token: TOKEN,
      headers: new Headers(inbound),
      env: { ...base, PORTAL_BRIDGE_SECRET: "bridge-secret-1" },
      fetch: withSecret.fetch,
    });
    const headers = new Headers(withSecret.calls[0]?.init.headers);
    assert.equal(headers.get("x-portal-client-address"), expected, `${JSON.stringify(inbound)}: the vouched address did not cross`);
    assert.equal(headers.get("x-portal-bridge-secret"), "bridge-secret-1", `${JSON.stringify(inbound)}: the secret did not cross`);
  }

  // The token never shapes the path.
  for (const hostile of ["../admin", "a/b", `${TOKEN}?x=1`, ""]) {
    const probe = recordedFetch(() => jsonResponse(200, { email: INVITED_EMAIL }));
    await fetchInvitationAddress({ token: hostile, headers: new Headers(), env: base, fetch: probe.fetch });
    assert.equal(probe.calls[0]?.url, `${BACKEND_ORIGIN}${INVITATION_ADDRESS_PATH}`, `token ${hostile} shaped the path`);
  }

  // Any answer but a 200 carrying an address is no address, and says which
  // of three things happened: no such invitation, a limit, or an outage.
  const none = { ok: false, reason: "unavailable" };
  for (const [answer, expected] of [
    [() => jsonResponse(404, { error: { code: "not_found", message: "x" }, request_id: "r" }), { ok: false, reason: "refused" }],
    [() => jsonResponse(422, {}), { ok: false, reason: "refused" }],
    [() => jsonResponse(429, {}, { "retry-after": "17" }), { ok: false, reason: "rate-limited", retryAfter: 17 }],
    [() => jsonResponse(429, {}), { ok: false, reason: "rate-limited" }],
    [() => jsonResponse(500, {}), none],
    [() => jsonResponse(302, {}, { location: "https://evil.example" }), none],
    [() => new Response("<html/>", { status: 200 }), none],
    [() => jsonResponse(200, {}), none],
    [() => jsonResponse(200, { email: 42 }), none],
    [() => jsonResponse(200, { email: "not-an-address" }), none],
    [(): Response => { throw new Error("connection refused"); }, none],
  ] as Array<[() => Response, object]>) {
    const probe = recordedFetch(answer);
    assert.deepEqual(
      await fetchInvitationAddress({ token: TOKEN, headers: new Headers(), env: base, fetch: probe.fetch }),
      expected,
      "an answer without an address gave the wrong reason",
    );
  }

  // A backend that never answers is refused at the named bound.
  const hanging = recordedFetch((_url: URL, init: RequestInit) => new Promise<Response>((_resolve, reject) => {
    init.signal?.addEventListener("abort", () => {
      reject(new DOMException("aborted", "AbortError"));
    });
  }));
  const started = Date.now();
  const bounded = await fetchInvitationAddress({ token: TOKEN, headers: new Headers(), env: base, fetch: hanging.fetch, timeoutMs: 20 });
  assert.deepEqual(bounded, none, "a hanging backend answered an address");
  assert.ok(Date.now() - started < 2_000, "the address call waited on a hanging backend");
  assert.equal(hanging.calls[0]?.init.signal?.aborted, true, "the hanging backend call was not aborted at the bound");

  // Nor may a backend hold the request open by sending headers and then no
  // body: the bound covers reading the answer too.
  const stalled = recordedFetch((_url: URL, init: RequestInit) =>
    new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          init.signal?.addEventListener("abort", () => controller.error(new DOMException("aborted", "AbortError")));
        },
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    ));
  const outcome = await Promise.race([
    fetchInvitationAddress({ token: TOKEN, headers: new Headers(), env: base, fetch: stalled.fetch, timeoutMs: 20 }),
    new Promise<string>((resolve) => { setTimeout(() => resolve("still waiting"), 1_000).unref(); }),
  ]);
  assert.deepEqual(outcome, none, "a body that never arrives holds the request open");
});

// ----------------------------------------------------- the emailed link

/** A cookie store as a client leaves it after asking for a code. */
function clientBrowser(init: Record<string, string> = {}): ReturnType<typeof makeCookieStore> {
  return makeCookieStore({ [VERIFIER_KEY]: JSON.stringify("verifier-1"), ...init });
}

/** A provider that exchanges a live code for a session. */
function liveExchange(): ReturnType<typeof recordedFetch> {
  return recordedFetch(
    supabaseAuthHandler({
      exchange: () =>
        jsonResponse(200, {
          ...sessionJson({ accessToken: "access-1", refreshToken: "refresh-1" }),
        }),
    }),
  );
}

test("the emailed link brings the client back to their invitation, carried in an http-only cookie", async () => {
  const { handleAuthCallback, CALLBACK_ERROR_PATH, UNAVAILABLE_REASON } = await load<typeof import("../src/lib/auth/callback")>("../src/lib/auth/callback",
    "WO-10 AC-2: /auth/callback",
  );
  const { PENDING_INVITATION_COOKIE, INVITATION_FLOW } = await load<typeof import("../src/lib/auth/pending-invitation")>("../src/lib/auth/pending-invitation", "WO-10 AC-2: the pending-invitation cookie");
  const env = setAppEnv();
  const restoreConsole = quietConsole();
  try {
    // The same browser, the link live: back to the invitation, signed in.
    const store = clientBrowser({ [PENDING_INVITATION_COOKIE]: TOKEN });
    const provider = liveExchange();
    const result = await handleAuthCallback(store.adapter, { code: "auth-code-1", next: null, flow: INVITATION_FLOW, fetch: provider.fetch });
    assert.equal(result.ok, true, "a live link did not sign the client in");
    assert.equal(result.redirectTo, `/invite/${TOKEN}`, "the link did not bring the client back to the invitation");
    assert.match(storedSession(store.jar, STORAGE_KEY), /access-1/, "no session was stored");
    assert.equal(store.jar.has(PENDING_INVITATION_COOKIE), false, "the pending invitation outlived its use");
    assert.ok(provider.calls.some((call) => call.url.includes("grant_type=pkce")), "the code was never exchanged");

    // A dead link: the client's error page, and the way back is kept.
    const dead = clientBrowser({ [PENDING_INVITATION_COOKIE]: TOKEN });
    const used = recordedFetch(supabaseAuthHandler({ exchange: () => jsonResponse(400, { error: "invalid_grant", error_description: "Invalid authorization code" }) }));
    const deadResult = await handleAuthCallback(dead.adapter, { code: "auth-code-dead", next: null, flow: INVITATION_FLOW, fetch: used.fetch });
    assert.equal(deadResult.ok, false);
    assert.equal(deadResult.redirectTo, `${ERROR_PAGE}?flow=${INVITATION_FLOW}`, "a dead link does not land on the client's error page");
    assert.equal(dead.jar.has(STORAGE_KEY), false);
    assert.equal(dead.jar.has(VERIFIER_KEY), false, "the verifier survived a dead link");
    assert.equal(dead.jar.has(PENDING_INVITATION_COOKIE), true, "a dead link dropped the way back");

    // A link opened where no code was asked for is a dead link, not an
    // outage: the provider is not asked, and the copy is the dead one's.
    const elsewhere = makeCookieStore({ [PENDING_INVITATION_COOKIE]: TOKEN });
    const never = recordedFetch(() => {
      throw new Error("the provider must not be asked without a verifier"); // i18n-ok: developer-facing harness error, never rendered
    });
    const otherBrowser = await handleAuthCallback(elsewhere.adapter, { code: "auth-code-1", next: null, flow: INVITATION_FLOW, fetch: never.fetch });
    assert.equal(otherBrowser.redirectTo, `${ERROR_PAGE}?flow=${INVITATION_FLOW}`);
    assert.ok(!otherBrowser.redirectTo.includes(UNAVAILABLE_REASON), "a link without its verifier was called an outage");
    assert.equal(never.calls.length, 0, "the provider was asked without a verifier");

    // A transient failure keeps the verifier and the invitation: the same
    // link works when the provider is back.
    const flaky = clientBrowser({ [PENDING_INVITATION_COOKIE]: TOKEN });
    const down = recordedFetch(() => {
      throw new Error("connection refused");
    });
    const later = await handleAuthCallback(flaky.adapter, { code: "auth-code-1", next: null, flow: INVITATION_FLOW, fetch: down.fetch });
    assert.equal(later.redirectTo, `${ERROR_PAGE}?flow=${INVITATION_FLOW}&reason=${UNAVAILABLE_REASON}`);
    assert.equal(flaky.jar.has(VERIFIER_KEY), true, "a transient failure burned the verifier");
    assert.equal(flaky.jar.has(PENDING_INVITATION_COOKIE), true, "a transient failure dropped the way back");
    assert.equal(CALLBACK_ERROR_PATH, ERROR_PAGE);
  } finally {
    restoreConsole();
    env.restore();
  }
});

test("the client flow ignores `next`, and the internal flow never follows a stale pending invitation", async () => {
  const { handleAuthCallback } = await load<typeof import("../src/lib/auth/callback")>("../src/lib/auth/callback", "WO-10 AC-2: /auth/callback");
  const { PENDING_INVITATION_COOKIE, INVITATION_FLOW } = await load<typeof import("../src/lib/auth/pending-invitation")>("../src/lib/auth/pending-invitation", "WO-10 AC-2: the pending-invitation cookie");
  const env = setAppEnv();
  const restoreConsole = quietConsole();
  try {
    for (const next of ["//evil.example", "/admin", "https://evil.example", "/\\evil.example"]) {
      const store = clientBrowser({ [PENDING_INVITATION_COOKIE]: TOKEN });
      const result = await handleAuthCallback(store.adapter, { code: "auth-code-1", next, flow: INVITATION_FLOW, fetch: liveExchange().fetch });
      assert.equal(result.redirectTo, `/invite/${TOKEN}`, `next ${next} turned the client flow aside`);
    }
    // A pending invitation whose cookie is not a token is no invitation.
    for (const tossed of ["evil/../../x", "", "x".repeat(400)]) {
      const store = clientBrowser({ [PENDING_INVITATION_COOKIE]: tossed });
      const result = await handleAuthCallback(store.adapter, { code: "auth-code-1", next: null, flow: INVITATION_FLOW, fetch: liveExchange().fetch });
      assert.equal(result.redirectTo, `${ERROR_PAGE}?flow=${INVITATION_FLOW}`, `a tossed cookie ${tossed.slice(0, 12)} shaped the redirect`);
      assert.ok(result.redirectTo.startsWith("/auth/callback/error"));
    }
    // Signed in through the link, but this browser has no pending
    // invitation: the client's error page, not `/` and not a bare `/invite`.
    const noPending = clientBrowser();
    const signedIn = await handleAuthCallback(noPending.adapter, { code: "auth-code-1", next: null, flow: INVITATION_FLOW, fetch: liveExchange().fetch });
    assert.equal(signedIn.redirectTo, `${ERROR_PAGE}?flow=${INVITATION_FLOW}`);
    assert.equal(noPending.jar.has(STORAGE_KEY), true, "the sign-in itself failed");

    // The internal flow is WO-08's: no marker, the validated `next` wins,
    // whatever cookie a client flow left behind.
    const internal = clientBrowser({ [PENDING_INVITATION_COOKIE]: TOKEN });
    const unchanged = await handleAuthCallback(internal.adapter, { code: "auth-code-1", next: "/admin/projects?tab=1", fetch: liveExchange().fetch });
    assert.equal(unchanged.redirectTo, "/admin/projects?tab=1", "a stale pending invitation captured the internal flow");
  } finally {
    restoreConsole();
    env.restore();
  }
});

test("the callback's error page speaks to a client, and offers the way back when there is one", async () => {
  const { callbackErrorCopy, CallbackErrorView } = await load<typeof import("../src/app/auth/callback/error/page")>(
    "../src/app/auth/callback/error/page",
    "WO-10 AC-2: the callback's error page",
  );
  const { getDictionary } = await import("../src/i18n");
  const { PENDING_INVITATION_COOKIE, INVITATION_FLOW } = await load<typeof import("../src/lib/auth/pending-invitation")>("../src/lib/auth/pending-invitation", "WO-10 AC-2: the pending-invitation cookie");
  const t = getDictionary("en").auth;

  const client = callbackErrorCopy(undefined, INVITATION_FLOW);
  assert.equal(client.title, t.callbackClientErrorTitle, "a client is shown the internal user's copy");
  assert.equal(client.actionHref, null, "a client with no pending invitation is sent somewhere");
  const internal = callbackErrorCopy(undefined);
  assert.equal(internal.title, t.callbackErrorTitle, "the internal page changed");
  assert.equal(internal.actionHref, "/login");
  assert.notEqual(client.title, internal.title);
  assert.notEqual(client.body, internal.body);
  const unavailable = callbackErrorCopy("unavailable", INVITATION_FLOW);
  assert.equal(unavailable.title, t.callbackClientUnavailableTitle);
  assert.notEqual(unavailable.title, client.title, "the two landing reasons share copy");

  const wayBack = callbackErrorCopy(undefined, INVITATION_FLOW, TOKEN);
  assert.equal(wayBack.actionHref, `/invite/${TOKEN}`);
  assert.equal(wayBack.action, t.callbackClientAction);
  for (const tossed of ["evil/../../x", "", "x".repeat(400)]) {
    assert.equal(callbackErrorCopy(undefined, INVITATION_FLOW, tossed).actionHref, null, "a tossed cookie became a link");
  }
  assert.ok(PENDING_INVITATION_COOKIE.length > 0);

  // The page itself: its title is a heading, and a client with nothing
  // pending is taken to the invitation entry, never the internal sign-in.
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { createElement } = await import("react");
  const page = renderToStaticMarkup(createElement(CallbackErrorView, client));
  assert.ok(page.includes(`<h1>${client.title}</h1>`), "the error page has no heading");
  assert.ok(page.includes('href="/invite"'), "the way out is not the invitation entry");
});

// ------------------------------------------------------ the page's part

test("the page sends the token to the application, never an address, and the application asks the provider", async () => {
  const { InvitationFlow } = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-2: the invitation screen",
  );
  const restoreConsole = quietConsole();
  const app = createApp();
  const ui = await renderUi(
    React.createElement(InvitationFlow, { token: TOKEN, hasSession: false, replace: () => undefined, fetchImpl: app.fetch }),
    `https://app.test/invite/${TOKEN}`,
  );
  try {
    const t = (await import("../src/i18n")).getDictionary("en").invite;
    const body = ui.dom.window.document.body;
    await React.act(async () => {
      click(ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
    });
    await settle();
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
    });
    await settle();
    const codeRequest = callsTo(app.browserCalls, CODE_PATH)[0];
    assert.ok(codeRequest, "the page did not call the application's request-code route");
    assert.deepEqual(codeRequest.body, { token: TOKEN }, "the page sent more than the token");
    assert.deepEqual(callsTo(app.browserCalls, ADDRESS_UPSTREAM), [], "the page called the address route itself");
    // The application did the rest: the backend's address route, then the
    // provider, for the invited address alone.
    assert.deepEqual(
      app.upstreamCalls.map((call) => call.path),
      ["/api/v1/invitations/preview", ADDRESS_UPSTREAM, OTP_UPSTREAM],
    );
    assert.equal((app.providerCalls[0]?.body as { email?: string }).email, INVITED_EMAIL);
    // The page learned the code was sent, and shows where it went — masked.
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.codeSentTitle), "the page does not say a code was sent");
    assert.ok(!text.includes(INVITED_EMAIL), "the page was shown the address");

    // The code the person types goes back with the token, and nothing else.
    const codeInput = body.querySelector("input[autocomplete='one-time-code']") as HTMLInputElement;
    assert.ok(codeInput, "no code entry");
    await React.act(async () => {
      setInputValue(ui.dom, codeInput, CODE);
      submitForm(ui.dom, codeInput.closest("form") as HTMLFormElement);
    });
    await settle();
    const verifyRequest = callsTo(app.browserCalls, VERIFY_PATH)[0];
    assert.ok(verifyRequest, "the page did not call the application's verify route");
    assert.deepEqual(verifyRequest.body, { token: TOKEN, code: CODE }, "the page sent more than the token and the code");
    for (const call of app.browserCalls) {
      assert.ok(!JSON.stringify(call.body ?? {}).includes(INVITED_EMAIL), `the page sent the address to ${call.path}`);
    }
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("the provider's resend limit is honoured on the page: resend waits, and a 429 shows the waiting time", async (context) => {
  const { InvitationFlow } = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-2: the invitation screen",
  );
  const { RESEND_WINDOW_SECONDS } = await routes();
  const restoreConsole = quietConsole();
  // One clock for the page and the test.
  context.mock.timers.enable({ apis: ["setInterval", "Date"], now: Date.now() });
  const app = createApp();
  const ui = await renderUi(
    React.createElement(InvitationFlow, { token: TOKEN, hasSession: false, replace: () => undefined, fetchImpl: app.fetch }),
    `https://app.test/invite/${TOKEN}`,
  );
  try {
    const t = (await import("../src/i18n")).getDictionary("en").invite;
    const body = ui.dom.window.document.body;
    await React.act(async () => {
      click(ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
    });
    await settle();
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
    });
    await settle();
    // The first request went through. While the provider's window is
    // open, the waiting control carries the waiting copy and the seconds;
    // it is not the plain resend label yet.
    const waiting = (): HTMLButtonElement | null => [...body.querySelectorAll("button")].find((b) => (b.textContent ?? "").includes(String(RESEND_WINDOW_SECONDS))) ?? null;
    const control = (): HTMLButtonElement | null => [...body.querySelectorAll("button")].find((b) => (b.textContent ?? "").trim() === t.resend) ?? null;
    assert.ok(waiting(), "no waiting control once the code was sent");
    assert.equal(waiting()?.disabled, true, "resend is offered inside the provider's window");
    assert.ok((waiting()?.textContent ?? "").includes(String(RESEND_WINDOW_SECONDS)), "the resend control does not show the waiting time");
    assert.equal(control(), null, "the plain resend label is shown inside the window");
    // Halfway through the window it is still closed, and counting.
    await React.act(async () => {
      context.mock.timers.tick(30_000);
    });
    assert.equal(waiting()?.disabled ?? true, true, "resend opened early");
    // Past the window it opens, and one more request goes out.
    await React.act(async () => {
      context.mock.timers.tick(RESEND_WINDOW_SECONDS * 1_000);
    });
    await settle();
    const open = buttonByText(body, t.resend);
    assert.ok(open, "the resend control did not open after the window");
    assert.equal(open.disabled, false);
    await React.act(async () => {
      click(ui.dom, open);
    });
    await settle();
    assert.equal(callsTo(app.browserCalls, CODE_PATH).length, 2, "resend did not request another code");
    assert.equal(app.providerCalls.length, 2);
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("a rate-limited code request shows the waiting time, and the page never learns the address", async () => {
  const { InvitationFlow } = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-2: the invitation screen",
  );
  const restoreConsole = quietConsole();
  const app = createApp({ provider: { otp: () => resendTooSoon(41) } });
  const ui = await renderUi(
    React.createElement(InvitationFlow, { token: TOKEN, hasSession: false, replace: () => undefined, fetchImpl: app.fetch }),
    `https://app.test/invite/${TOKEN}`,
  );
  try {
    const t = (await import("../src/i18n")).getDictionary("en").invite;
    const body = ui.dom.window.document.body;
    await React.act(async () => {
      click(ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
    });
    await settle();
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
    });
    await settle();
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.rateLimitedTitle), "no rate-limit copy");
    assert.ok(text.includes(t.rateLimitedBody.replace("{seconds}", "42")), "the waiting time is not shown");
    assert.ok(!text.includes(INVITED_EMAIL));
    // The person may hold the code already: a phone reloads the page on
    // the way back from the mail app. The entry opens, and does not claim
    // that anything was sent.
    const entry = body.querySelector("input[autocomplete='one-time-code']") as HTMLInputElement | null;
    assert.ok(entry, "a code already in the inbox has nowhere to be typed");
    assert.ok(!text.includes(t.codeSentTitle), "the page claims a code was sent");
    assert.ok(!text.includes(t.codeSentBody.split("{")[0] ?? ""), "the page claims a code is on its way");
    assert.ok(text.includes(t.codeEntryTitle), "the entry does not say what it is for");
    await React.act(async () => {
      setInputValue(ui.dom, entry, CODE);
      submitForm(ui.dom, entry.closest("form") as HTMLFormElement);
    });
    await settle();
    assert.equal(callsTo(app.backendCalls, "/api/v1/invitations/accept").length, 1, "the code in the inbox did not sign the client in");
    assert.equal(callsTo(app.backendCalls, "/api/v1/consents").length, 1, "the consent given on the page was lost");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("the page never calls an unsent code a wrong code, nor an outage a finished sign-in", async () => {
  const { InvitationFlow } = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-2: the invitation screen",
  );
  const t = (await import("../src/i18n")).getDictionary("en").invite;
  const restoreConsole = quietConsole();
  /** Drive the page to the code request, and on to the code when `code` is given. */
  const drive = async (setup: Parameters<typeof createApp>[0], code?: string): Promise<string> => {
    const app = createApp(setup);
    const ui = await renderUi(
      React.createElement(InvitationFlow, { token: TOKEN, hasSession: false, replace: () => undefined, fetchImpl: app.fetch }),
      `https://app.test/invite/${TOKEN}`,
    );
    try {
      const body = ui.dom.window.document.body;
      await React.act(async () => {
        click(ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
      });
      await React.act(async () => {
        click(ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
      });
      await settle();
      if (code !== undefined) {
        const input = body.querySelector("input[autocomplete='one-time-code']") as HTMLInputElement;
        await React.act(async () => {
          setInputValue(ui.dom, input, code);
          submitForm(ui.dom, input.closest("form") as HTMLFormElement);
        });
        await settle();
      }
      return [...body.querySelectorAll("[role='alert']")].map((node) => node.textContent ?? "").join(" ");
    } finally {
      await ui.unmount();
      ui.restore();
      app.restore();
    }
  };
  try {
    for (const otp of [
      () => providerError(400, "email_address_not_authorized"),
      () => providerError(500, "unexpected_failure"),
    ]) {
      assert.equal(await drive({ provider: { otp } }), t.codeNotSent);
    }
    assert.equal(
      await drive({ provider: { otp: () => providerError(429, "over_request_rate_limit") } }),
      t.rateLimitedBodyNoTime,
      "the page invented a waiting time",
    );
    const outage = await drive({ provider: { verify: () => providerError(500, "unexpected_failure") } }, CODE);
    assert.match(outage, /^The code could not be checked just now\. .*\(Reference: [0-9a-f]{32}\)$/);
    assert.ok(!outage.includes("Your sign-in worked"), "a sign-in that never happened is reported as done");
  } finally {
    restoreConsole();
  }
});
