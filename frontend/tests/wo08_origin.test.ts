// WO-08 AC-6 — the origin check: every state-changing route requires the
// Origin header to equal the deployment origin.
//
// Contract:
//   - a POST with a foreign Origin, no Origin, or "null" is refused 403
//   - a correct Origin with a forged Host passes: the deployment origin
//     never comes from the request
//   - a GET is not affected
//   - the deployment origin comes from the settings chain
//     (PORTAL_APP_ORIGIN, then Vercel's own variables), never from Host,
//     and with nothing configured a POST fails closed
//   - the sign-in and sign-out routes and the bridge all apply the check
//   - PORTAL_API_BASE_URL is validated at boot, naming the setting

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  STORAGE_KEY,
  makeCookieStore,
  plantVerifiedSession,
  recordedFetch,
  jsonResponse,
  setSupabaseEnv,
  quietConsole,
  withJwks,
  backendCalls,
} from "./wo08_helpers";
import { deploymentOrigin, checkOrigin, isStateChanging } from "../src/lib/api/origin";
import { bridgeRequest } from "../src/lib/api/bridge";
import { handleSignInRoute } from "../src/lib/auth/sign-in-route";
import { handleSignOutRoute } from "../src/lib/auth/sign-out-route";
import { validateApiBaseUrl } from "../src/lib/utils/settings";

const APP_ORIGIN = "https://app.test";

function setOriginEnv(extra: Record<string, string> = {}): void {
  setSupabaseEnv();
  process.env.PORTAL_API_BASE_URL = "https://backend.test";
  process.env.PORTAL_APP_ORIGIN = APP_ORIGIN;
  delete process.env.PORTAL_BRIDGE_SECRET;
  for (const [key, value] of Object.entries(extra)) process.env[key] = value;
}

test("the deployment origin comes from the settings chain, never from the request", () => {
  delete process.env.PORTAL_APP_ORIGIN;
  delete process.env.VERCEL_PROJECT_PRODUCTION_URL;
  delete process.env.VERCEL_URL;
  delete process.env.VERCEL_ENV;
  assert.equal(deploymentOrigin({}), null, "nothing configured must yield no origin");

  assert.equal(deploymentOrigin({ PORTAL_APP_ORIGIN: "https://app.example" }), "https://app.example");
  assert.equal(
    deploymentOrigin({
      VERCEL_ENV: "production",
      VERCEL_PROJECT_PRODUCTION_URL: "app.example.com",
      VERCEL_URL: "app-abc123.vercel.app",
    }),
    "https://app.example.com",
    "production must trust the production domain",
  );
  assert.equal(
    deploymentOrigin({
      VERCEL_ENV: "preview",
      VERCEL_PROJECT_PRODUCTION_URL: "app.example.com",
      VERCEL_URL: "app-git-x-abc123.vercel.app",
    }),
    "https://app-git-x-abc123.vercel.app",
    "a preview must trust its own deployment URL",
  );
  assert.equal(deploymentOrigin({ VERCEL_URL: "app-abc123.vercel.app" }), "https://app-abc123.vercel.app");
});

test("a foreign, missing or null Origin on a POST is refused; a GET is not affected", () => {
  setOriginEnv();
  const headers = (origin?: string): Headers => {
    const h = new Headers({ host: "evil.example" });
    if (origin !== undefined) h.set("origin", origin);
    return h;
  };
  assert.equal(isStateChanging("POST"), true);
  assert.equal(isStateChanging("PATCH"), true);
  assert.equal(isStateChanging("PUT"), true);
  assert.equal(isStateChanging("DELETE"), true);
  assert.equal(isStateChanging("GET"), false);
  assert.equal(isStateChanging("HEAD"), false);

  assert.equal(checkOrigin("POST", headers("https://evil.example")), false, "a foreign origin passed");
  assert.equal(checkOrigin("POST", headers()), false, "a missing origin passed");
  assert.equal(checkOrigin("POST", headers("null")), false, "the literal null origin passed");
  assert.equal(checkOrigin("POST", headers("https://app.test.evil.example")), false, "a suffix-matching origin passed");
  // The correct origin passes with a forged Host: Host is never consulted.
  assert.equal(checkOrigin("POST", headers(APP_ORIGIN)), true, "the correct origin was refused");
  assert.equal(checkOrigin("POST", new Headers({ origin: `${APP_ORIGIN}/` })), true, "a trailing slash must not fail the check");
  assert.equal(checkOrigin("GET", headers()), true, "a GET needs no origin");
});

test("nothing configured fails closed for a POST", () => {
  delete process.env.PORTAL_APP_ORIGIN;
  delete process.env.VERCEL_PROJECT_PRODUCTION_URL;
  delete process.env.VERCEL_URL;
  delete process.env.VERCEL_ENV;
  assert.equal(checkOrigin("POST", new Headers({ origin: APP_ORIGIN })), false, "a POST passed with no configured origin");
});

test("the bridge refuses a wrong-origin POST and passes a right-origin POST", async () => {
  const restore = quietConsole();
  try {
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    setOriginEnv();
    const call = {
      method: "POST",
      segments: ["v1", "admin", "projects"],
      rawPathname: "/api/v1/admin/projects",
      search: "",
      body: null,
      headers: new Headers(),
    };
    const refused = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const bad = await bridgeRequest(
      { ...call, headers: new Headers({ origin: "https://evil.example" }) },
      { adapter: store.adapter, fetch: refused.fetch },
    );
    assert.equal(bad.status, 403, "a foreign-origin POST was forwarded");
    const body = (await bad.json()) as { error?: { code?: string }; request_id?: string };
    assert.equal(body.error?.code, "forbidden");
    assert.ok(body.request_id, "no request id on the refusal");
    assert.equal(refused.calls.length, 0, "the wrong-origin POST reached the backend");
    const missing = await bridgeRequest(call, { adapter: store.adapter, fetch: refused.fetch });
    assert.equal(missing.status, 403, "a POST without an Origin was forwarded");

    const allowed = recordedFetch(withJwks(() => jsonResponse(201, { id: "p1" })));
    const good = await bridgeRequest(
      { ...call, headers: new Headers({ origin: APP_ORIGIN, host: "evil.example" }) },
      { adapter: store.adapter, fetch: allowed.fetch },
    );
    assert.equal(good.status, 201, "a correct-origin POST with a forged Host was refused");
    assert.equal(backendCalls(allowed).length, 1);
  } finally {
    restore();
  }
});

test("the sign-in route applies the origin check before anything else", async () => {
  const restore = quietConsole();
  try {
    setOriginEnv();
    const store = makeCookieStore();
    const provider = recordedFetch(() => {
      throw new Error("the provider must not be called for a refused origin");
    });
    const refused = await handleSignInRoute(store.adapter, {
      origin: "https://evil.example",
      body: { email: "owner@example.test" },
      fetch: provider.fetch,
    });
    assert.equal(refused.status, 403, "the sign-in route forwarded a foreign origin");
    const missing = await handleSignInRoute(store.adapter, { origin: null, body: { email: "owner@example.test" }, fetch: provider.fetch });
    assert.equal(missing.status, 403, "the sign-in route forwarded a missing origin");
    assert.equal(provider.calls.length, 0, "the provider was called despite a refused origin");

    const okProvider = recordedFetch(() => jsonResponse(200, {}));
    const accepted = await handleSignInRoute(store.adapter, {
      origin: APP_ORIGIN,
      body: { email: "owner@example.test" },
      fetch: okProvider.fetch,
    });
    assert.equal(accepted.status, 200, "a correct-origin sign-in was refused");
  } finally {
    restore();
  }
});

test("the sign-out route applies the origin check", async () => {
  const restore = quietConsole();
  try {
    setOriginEnv();
    const store = makeCookieStore();
    await plantVerifiedSession(store, { refreshToken: "refresh-1" });
    const provider = recordedFetch(withJwks(() => new Response(null, { status: 204 })));
    const refused = await handleSignOutRoute(store.adapter, { origin: "https://evil.example", fetch: provider.fetch });
    assert.equal(refused.status, 403);
    assert.equal(provider.calls.length, 0, "the provider saw a sign-out with a foreign origin");
    const accepted = await handleSignOutRoute(store.adapter, { origin: APP_ORIGIN, fetch: provider.fetch });
    assert.equal(accepted.status, 200);
    assert.equal(store.jar.has(STORAGE_KEY), false, "the session cookie survived sign-out");
  } finally {
    restore();
  }
});

test("PORTAL_API_BASE_URL is validated at boot, naming the setting", () => {
  assert.ok(validateApiBaseUrl("https://backend.test", { production: true }).ok);
  assert.ok(validateApiBaseUrl("http://localhost:8000", { production: false }).ok);

  const cases: Array<[string, boolean]> = [
    ["https://backend.test/v1", true], // a path
    ["https://backend.test/?x=1", true], // a query
    ["https://backend.test#f", true], // a fragment
    ["backend.test", true], // no scheme
    ["ftp://backend.test", true], // a foreign scheme
    ["http://backend.test", true], // http in production
    ["https://backend.test/v1", false],
  ];
  for (const [value, production] of cases) {
    const result = validateApiBaseUrl(value, { production });
    assert.equal(result.ok, false, `${value} (production=${production}) was accepted`);
    if (!result.ok) assert.ok(result.reason.includes("PORTAL_API_BASE_URL"), "the failure does not name the setting");
  }
  const httpLocal = validateApiBaseUrl("http://localhost:8000", { production: false });
  assert.ok(httpLocal.ok, "http must be allowed outside production");
});

test("a malformed PORTAL_APP_ORIGIN fails closed with an error log naming the setting", async () => {
  const restore = quietConsole();
  const errors: string[] = [];
  const originalError = console.error;
  console.error = (message: string) => errors.push(String(message));
  try {
    setOriginEnv({ PORTAL_APP_ORIGIN: "https://app.test/some/path" });
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    const transport = recordedFetch(withJwks(() => jsonResponse(200, {})));
    const response = await bridgeRequest(
      {
        method: "POST",
        segments: ["v1", "admin", "projects"],
        rawPathname: "/api/v1/admin/projects",
        search: "",
        body: null,
        headers: new Headers({ origin: "https://app.test" }),
      },
      { adapter: store.adapter, fetch: transport.fetch },
    );
    assert.equal(response.status, 403, "a POST passed with a malformed PORTAL_APP_ORIGIN");
    assert.ok(
      errors.some((line) => line.includes("PORTAL_APP_ORIGIN")),
      "no error log names the setting",
    );
  } finally {
    console.error = originalError;
    restore();
  }
});
