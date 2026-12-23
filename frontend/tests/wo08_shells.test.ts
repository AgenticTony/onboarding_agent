// WO-08 AC-4 — the shells gate on the server and tell the truth about why.
//
// Contract:
//   - no session: the admin shell redirects to /login, the client shell to
//     the invitation entry /invite (WO-10 changed the one constant)
//   - a session the API answers 403 for: the no-access state, not a
//     redirect, not the unreachable state
//   - the API unreachable or answering 503: the cannot-reach state, never
//     "no access" for a service that could not be asked
//   - a member: the shell renders
//   - both shells have loading and error states, and every state's copy
//     comes from the dictionary

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import * as ReactDOMServer from "react-dom/server";
import * as React from "react";

import {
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
} from "./wo08_helpers";
import { gateShell } from "../src/lib/auth/shell-gate";
import { CLIENT_SIGN_IN_PATH } from "../src/lib/auth/client-sign-in-path";
import { NoAccessView } from "../src/components/shell/no-access";
import { MembershipAmbiguousView } from "../src/components/shell/membership-ambiguous";
import { ServiceUnreachable } from "../src/components/shell/service-unreachable";
import { WrongShellView } from "../src/components/shell/wrong-shell";
import { AdminLoading } from "../src/app/admin/loading";
import { AdminError } from "../src/app/admin/error";
import { ClientLoading } from "../src/app/p/loading";
import { ClientError } from "../src/app/p/error";
import { getDictionary } from "../src/i18n";

const APP_ROOT = join(import.meta.dirname, "..");
const SRC = join(APP_ROOT, "src");

function setShellEnv(): void {
  setSupabaseEnv();
  process.env.PORTAL_API_BASE_URL = "https://backend.test";
  delete process.env.PORTAL_BRIDGE_SECRET;
  delete process.env.PORTAL_APP_ORIGIN;
}

function memberBackend(kind: string = "org_member"): ReturnType<typeof recordedFetch>["fetch"] {
  return recordedFetch(withJwks(() => jsonResponse(200, { user_id: "11111111-1111-4111-8111-111111111111", kind, role: "owner" }))).fetch;
}

test("no session: the admin shell redirects to /login and the client shell to the constant", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const store = makeCookieStore();
    const admin = await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: memberBackend() });
    assert.deepEqual(admin, { kind: "redirect", to: "/login" });
    const client = await gateShell(store.adapter, { audience: "project_member", signInPath: CLIENT_SIGN_IN_PATH, fetch: memberBackend() });
    assert.deepEqual(client, { kind: "redirect", to: "/invite" }, "the client shell must send a visitor without a session to the invitation entry");
    // WO-10 changed the constant: a client's way in is their invitation
    // link, so the entry says so with a contact hint — it is not the
    // internal sign-in page.
    assert.equal(CLIENT_SIGN_IN_PATH, "/invite", "the client sign-in path must be the invitation entry");
    assert.notEqual(CLIENT_SIGN_IN_PATH, "/login", "the client shell sends a client to the internal sign-in page");
  } finally {
    restore();
  }
});

test("a session the API refuses with 403 not_a_member is the no-access state", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    const backend = recordedFetch(withJwks(() =>
      jsonResponse(403, { error: { code: "not_a_member", message: "This account is not an active member." }, request_id: "req-1" })));
    const decision = await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: backend.fetch });
    assert.deepEqual(decision, { kind: "no-access" }, "a 403 not_a_member must be the no-access state");
  } finally {
    restore();
  }
});

test("a 403 forbidden (an active member the portal cannot place) is not the no-access page", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    const backend = recordedFetch(withJwks(() =>
      jsonResponse(403, { error: { code: "forbidden", message: "memberships do not name one organisation" }, request_id: "req-4" })));
    const decision = await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: backend.fetch });
    assert.deepEqual(decision, { kind: "forbidden" }, "a 403 forbidden must not be the no-access state");
  } finally {
    restore();
  }
});

test("a misconfigured Supabase setting is the cannot-reach state, never a redirect", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const previousKey = process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
    delete process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY;
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    const decision = await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: memberBackend() });
    assert.deepEqual(decision, { kind: "unreachable" }, "a misconfigured deployment sent a signed-in visitor to sign-in");
    process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY = previousKey;
  } finally {
    setSupabaseEnv();
    restore();
  }
});

test("the API unreachable is the cannot-reach state, never no-access", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    const down = recordedFetch(withJwks(() => {
      throw new Error("connection refused");
    }));
    assert.deepEqual(
      await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: down.fetch }),
      { kind: "unreachable" },
    );
    const refusing = recordedFetch(withJwks(() =>
      jsonResponse(503, { error: { code: "service_unavailable", message: "down" }, request_id: "req-2" })));
    assert.deepEqual(
      await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: refusing.fetch }),
      { kind: "unreachable" },
      "a 503 answer must not be shown as no-access",
    );
  } finally {
    restore();
  }
});

test("a member renders, and a token the API refuses redirects to sign-in", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const store = makeCookieStore();
    await plantVerifiedSession(store);
    assert.deepEqual(
      await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: memberBackend() }),
      { kind: "member" },
    );
    const clientOnAdmin = await gateShell(store.adapter, {
      audience: "org_member",
      signInPath: "/login",
      fetch: memberBackend("project_member"),
    });
    assert.deepEqual(clientOnAdmin, { kind: "wrong-shell" }, "a client on the admin side is the wrong-shell state, not no-access");
    const stale = recordedFetch(withJwks(() =>
      jsonResponse(401, { error: { code: "unauthorized", message: "expired" }, request_id: "req-3" })));
    assert.deepEqual(
      await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: stale.fetch }),
      { kind: "redirect", to: "/login" },
      "a session the backend refuses is not a no-access page",
    );
  } finally {
    restore();
  }
});

test("both shells have loading and error states whose copy is dictionary copy", () => {
  const t = getDictionary("en");
  const states: Array<[string, React.ReactElement, string]> = [
    ["admin loading", React.createElement(AdminLoading), t.shell.loading],
    ["admin error", React.createElement(AdminError, { error: new Error("x"), reset: () => undefined }), t.shell.error],
    ["client loading", React.createElement(ClientLoading), t.shell.clientLoading],
    ["client error", React.createElement(ClientError, { error: new Error("x"), reset: () => undefined }), t.shell.clientError],
  ];
  for (const [name, element, copy] of states) {
    const markup = ReactDOMServer.renderToStaticMarkup(element);
    assert.ok(markup.includes(copy), `the ${name} state does not render its dictionary copy`);
  }
});

test("the gate runs on the server, under the loading boundary", () => {
  const gate = readFileSync(join(SRC, "components", "shell", "gated-shell.tsx"), "utf8");
  assert.match(gate, /gateShell/, "the gate component does not gate through gateShell");
  assert.ok(!gate.includes('"use client"') && !gate.includes("'use client'"), "the gate component is a client component");
  for (const shell of ["admin", "p"]) {
    const layout = readFileSync(join(SRC, "app", shell, "layout.tsx"), "utf8");
    assert.ok(!layout.includes('"use client"') && !layout.includes("'use client'"), `${shell}/layout.tsx is a client component`);
    assert.doesNotMatch(layout, /gateShell/, `${shell}/layout.tsx runs the gate itself: the loading state could never show`);
    // The only await allowed in the layout is the cookie store: a network
    // await there would stream the shell before the gate decides.
    const awaits = [...layout.matchAll(/await\s+([A-Za-z]+)/g)].map((m) => m[1] ?? "");
    assert.deepEqual(awaits, ["cookies"], `${shell}/layout.tsx awaits more than the cookie store: ${awaits.join(", ")}`);
    assert.match(layout, /if \(!hasSessionCookie\(/, `${shell}/layout.tsx does no cookie-presence redirect before the boundary`);
    assert.match(layout, new RegExp(`redirect\\(${shell === "admin" ? "LOGIN_PATH" : "CLIENT_SIGN_IN_PATH"}\\)`), `${shell}/layout.tsx redirects nowhere before the boundary`);
    assert.match(layout, /Suspense/, `${shell}/layout.tsx renders no Suspense boundary around the gate`);
    assert.match(layout, /GatedShell/, `${shell}/layout.tsx does not render the gated shell`);
  }
});

test("a chunked session gates to member, and an answer with no known kind is unreachable", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const bigToken = await signedAccessToken({ padding: 4000 });
    const store = makeCookieStore();
    await plantVerifiedSession(store, { expiresIn: -60 });
    const { refreshSession } = await import("../src/lib/auth/proxy-session");
    await refreshSession(store.adapter, {
      fetch: recordedFetch(withJwks(supabaseAuthHandler({
        refresh: () => jsonResponse(200, {
          access_token: bigToken,
          token_type: "bearer",
          expires_in: 3600,
          refresh_token: "refresh-big",
          user: { id: "11111111-1111-4111-8111-111111111111", aud: "authenticated" },
        }),
      }))).fetch,
    });
    assert.ok([...store.jar].some(([name]) => /-auth-token\.\d+$/.test(name)), "fixture did not chunk");
    const decision = await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: memberBackend() });
    assert.deepEqual(decision, { kind: "member" }, "a chunked session does not gate to member");

    // A /me answer with no kind at all is not a wrong-shell decision.
    const weird = makeCookieStore();
    await plantVerifiedSession(weird);
    const weirdBackend = recordedFetch(withJwks(() => jsonResponse(200, { user_id: "11111111-1111-4111-8111-111111111111" })));
    assert.deepEqual(
      await gateShell(weird.adapter, { audience: "org_member", signInPath: "/login", fetch: weirdBackend.fetch }),
      { kind: "unreachable" },
      "an answer with no kind was treated as a membership decision",
    );
  } finally {
    restore();
  }
});

test("a key-set outage is the cannot-reach state, not a redirect", async () => {
  const restore = quietConsole();
  try {
    setShellEnv();
    const store = makeCookieStore();
    // A kid the cached key set cannot answer, so the key-set fetch really
    // happens; and a /me answer WITH a kind, so the unknown-kind rule
    // cannot mask the classification under test.
    const unknownKid = await signedAccessToken({ kid: "00000000-0000-4000-8000-000000000001" });
    plantSession(store, { accessToken: unknownKid });
    const transport = recordedFetch((url: URL) => {
      if (url.pathname === "/auth/v1/.well-known/jwks.json") {
        return jsonResponse(503, { error: "keyset down" });
      }
      return jsonResponse(200, { user_id: "11111111-1111-4111-8111-111111111111", kind: "org_member", role: "owner" });
    });
    const decision = await gateShell(store.adapter, { audience: "org_member", signInPath: "/login", fetch: transport.fetch });
    assert.deepEqual(decision, { kind: "unreachable" }, "a key-set outage sent a signed-in visitor to sign-in");
    assert.ok(transport.calls.some((c) => c.url.includes(".well-known/jwks.json")), "the key-set fetch never happened — the fixture is blind");
  } finally {
    restore();
  }
});

test("the no-access and cannot-reach states render dictionary copy", () => {
  const t = getDictionary("en");
  const noAccess = ReactDOMServer.renderToStaticMarkup(React.createElement(NoAccessView));
  assert.ok(noAccess.includes(t.shell.noAccessTitle), "the no-access page misses its title copy");
  assert.ok(noAccess.includes(t.shell.noAccessBody), "the no-access page misses its body copy");
  const unreachable = ReactDOMServer.renderToStaticMarkup(React.createElement(ServiceUnreachable));
  assert.ok(unreachable.includes(t.shell.unreachableRetry), "the cannot-reach page renders no retry control");
  assert.ok(unreachable.includes(t.shell.unreachableTitle), "the cannot-reach page misses its title copy");
  assert.ok(unreachable.includes(t.shell.unreachableBody), "the cannot-reach page misses its body copy");
  const wrongShell = ReactDOMServer.renderToStaticMarkup(React.createElement(WrongShellView, { audience: "admin" })).replace(/&#x27;/g, "'");
  assert.ok(wrongShell.includes(t.shell.wrongShellTitle), "the wrong-shell page misses its title copy");
  assert.ok(wrongShell.includes(t.shell.wrongShellAdminBody), "the wrong-shell page misses its body copy");
  // The three states are not each other's copy: confusing them is the defect
  // this criterion exists to prevent.
  assert.notEqual(t.shell.noAccessTitle, t.shell.unreachableTitle);
  assert.notEqual(t.shell.noAccessBody, t.shell.unreachableBody);
  assert.notEqual(t.shell.noAccessTitle, t.shell.wrongShellTitle);
  // Every refusal page offers sign-out: the button needs the router, so
  // the ELEMENT is pinned at the source — the rendered <SignOutButton />,
  // not the import, which deleting the element would leave behind.
  for (const page of ["no-access", "membership-ambiguous", "wrong-shell"]) {
    const source = readFileSync(join(SRC, "components", "shell", `${page}.tsx`), "utf8");
    assert.match(source, /<SignOutButton\s*\/>/, `${page} renders no sign-out element`);
  }
  const ambiguous = ReactDOMServer.renderToStaticMarkup(React.createElement(MembershipAmbiguousView)).replace(/&#x27;/g, "'");
  assert.ok(ambiguous.includes(t.shell.forbiddenTitle), "the ambiguous-membership page misses its title copy");
  assert.ok(ambiguous.includes(t.shell.forbiddenBody), "the ambiguous-membership page misses its body copy");
  assert.notEqual(t.shell.noAccessBody, t.shell.forbiddenBody, "the two 403 pages share copy");
});
