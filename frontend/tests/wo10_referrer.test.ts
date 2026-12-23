// WO-10 AC-5 — the token leaves no trace it does not need to.
//
// Contract:
//   - the invitation route sets `Referrer-Policy: no-referrer`, as route
//     metadata: the page's own address holds the token, so nothing the
//     page asks for may carry that address as a referrer
//   - after acceptance the token is replaced in the address bar by the
//     project URL: a replacement, never a push, and only ever `/p/{id}`
//   - a client's way in is the invitation entry, not the internal page
//   - the token travels no further than the page: not to the backend as
//     a referrer, not to the provider, not into a link on the page
//   - the invitation crosses the emailed link in the http-only cookie,
//     never in the link the provider sees

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import * as ReactDOMServer from "react-dom/server";
import * as React from "react";

import { quietConsole } from "./wo08_helpers";
import {
  createApp,
  load,
  renderUi,
  click,
  buttonByText,
  setInputValue,
  submitForm,
  settle,
  TOKEN,
  PROJECT_ID,
} from "./wo10_helpers";

const SRC = join(import.meta.dirname, "..", "src");
const INVITE_ROUTE = join(SRC, "app", "invite");
const CODE = "123456";

/** Drive a freshly opened page through sign-in to acceptance. */
async function acceptThroughCode(ui: Awaited<ReturnType<typeof renderUi>>): Promise<void> {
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
  const codeInput = body.querySelector("input[autocomplete='one-time-code']") as HTMLInputElement;
  assert.ok(codeInput, "no code entry");
  await React.act(async () => {
    setInputValue(ui.dom, codeInput, CODE);
    submitForm(ui.dom, codeInput.closest("form") as HTMLFormElement);
  });
  await settle();
}

test("the invitation route sets Referrer-Policy: no-referrer as its route metadata", async () => {
  // The route's own metadata: a static object Next renders into the
  // document's head before any script runs — the only reliable way a
  // meta referrer policy is applied.
  const route = await load<typeof import("../src/app/invite/[token]/page")>(
    "../src/app/invite/[token]/page",
    "WO-10 AC-5: the invitation route",
  );
  assert.equal(route.metadata.referrer, "no-referrer", "the invitation route's referrer policy is not no-referrer");
  assert.equal(Object.hasOwn(route.metadata, "referrer"), true, "the policy is inherited, not set on the route");
  // The page's address is a credential: crawlers are told to keep out.
  assert.deepEqual(route.metadata.robots, { index: false, follow: false }, "the invitation route may be indexed or its links followed");

  // The entry page (no token) carries the same policy: it is the client's
  // way in, one directory above the token.
  const entry = await load<typeof import("../src/app/invite/page")>("../src/app/invite/page", "WO-10 AC-5: the invitation entry page");
  assert.equal(entry.metadata.referrer, "no-referrer", "the invitation entry route's referrer policy is not no-referrer");

  // The policy lives where the route's metadata lives, and nothing under
  // the invitation route loosens it.
  for (const file of ["[token]/page.tsx", "page.tsx"]) {
    const source = readFileSync(join(INVITE_ROUTE, file), "utf8");
    assert.match(source, /referrer:\s*"no-referrer"/, `${file} does not set the no-referrer policy`);
    assert.doesNotMatch(source, /referrer:\s*"(?!no-referrer")[a-z-]+"/, `${file} sets a looser policy`);
    // A metadata object, not a per-request one: the policy is in the
    // first byte of the document, before any dynamic value.
    assert.match(source, /export const metadata/, `${file} has no static metadata export`);
  }
});

test("after acceptance the token is replaced in the address bar by the project URL", async () => {
  const { InvitationFlow } = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-5: the invitation screen",
  );
  const restoreConsole = quietConsole();
  const app = createApp();
  const replaced: string[] = [];
  const ui = await renderUi(
    React.createElement(InvitationFlow, {
      token: TOKEN,
      hasSession: false,
      replace: (href: string) => {
        replaced.push(href);
      },
      fetchImpl: app.fetch,
    }),
    `https://app.test/invite/${TOKEN}`,
  );
  try {
    await acceptThroughCode(ui);
    // Exactly one navigation, exactly the project URL: same origin, a
    // path, a UUID, and nothing else — no query, no fragment, no token.
    assert.deepEqual(replaced, [`/p/${PROJECT_ID}`], "the address bar was not replaced with the project URL");
    for (const href of replaced) {
      assert.match(href, /^\/p\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
      assert.ok(!href.includes(TOKEN), "the token survived the replacement");
    }
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }

  // A replacement, never a push: the token's address must not stay in the
  // history under the project's. The Next router is wired in the wrapper,
  // so the wrapper is pinned where it lives.
  const screen = readFileSync(join(SRC, "components", "client", "invitation-screen.tsx"), "utf8");
  assert.match(screen, /router\.replace\(/, "the screen does not replace the address bar");
  assert.doesNotMatch(screen, /router\.push\(/, "the screen pushes, leaving the token in the history");
});

test("a client's way in is the invitation entry, not the internal sign-in page", async () => {
  const { CLIENT_SIGN_IN_PATH } = await import("../src/lib/auth/client-sign-in-path");
  assert.equal(CLIENT_SIGN_IN_PATH, "/invite", "a visitor without a session is not sent to the invitation entry");
  assert.notEqual(CLIENT_SIGN_IN_PATH, "/login", "a client is sent to the internal sign-in page");

  // The entry exists and says so, with a contact hint and no form.
  const entry = await load<typeof import("../src/app/invite/page")>("../src/app/invite/page", "WO-10 AC-5: the invitation entry page");
  const t = (await import("../src/i18n")).getDictionary("en").invite;
  const element = await entry.default();
  const html = ReactDOMServer.renderToStaticMarkup(element);
  const text = html.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ");
  assert.ok(text.includes(t.noLinkTitle), "the entry page does not say an invitation link is needed");
  assert.ok(text.includes(t.noLinkBody), "the entry page does not say where the link is");
  assert.ok(html.includes(`<h1>${t.noLinkTitle}</h1>`), "the entry page has no heading");
  assert.ok(text.includes(t.contactUnknownHint), "the entry page has no contact hint");
  assert.equal(html.includes("<input"), false, "the entry page has a field");
  assert.equal(html.includes("<form"), false, "the entry page has a form");
});

test("the token travels no further than the page: no referrer, no provider, no link", async () => {
  const { InvitationFlow } = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-5: the invitation screen",
  );
  const restoreConsole = quietConsole();
  const app = createApp();
  const ui = await renderUi(
    React.createElement(InvitationFlow, { token: TOKEN, hasSession: false, replace: () => undefined, fetchImpl: app.fetch }),
    `https://app.test/invite/${TOKEN}`,
  );
  try {
    await acceptThroughCode(ui);
    // Nothing the application's server sent out carried a referrer of any
    // kind, and the token left the server only in the body of the three
    // calls the journey names.
    const carried = app.upstreamCalls.filter((call) => JSON.stringify(call.body ?? {}).includes(TOKEN));
    assert.deepEqual(
      carried.map((call) => call.path),
      [
        "/api/v1/invitations/preview",
        "/api/v1/invitations/address",
        "/api/v1/invitations/address",
        "/api/v1/invitations/accept",
      ],
      "the token reached somewhere outside the bodies of the journey's own routes",
    );
    assert.equal(
      app.providerCalls.some((call) => JSON.stringify([call.body, call.query.toString()]).includes(TOKEN)),
      false,
      "the provider was shown the token",
    );
    for (const call of app.upstreamCalls) {
      assert.equal(call.headers.get("referer"), null, `${call.path} was sent a referrer`);
      assert.equal(call.query.toString().includes(TOKEN), false, `${call.path} was sent the token in its query`);
      assert.equal(call.path.includes(TOKEN), false, `${call.path} was sent the token in its path`);
    }
    // The page itself links nowhere with the token in the address, and
    // never renders it.
    for (const link of ui.dom.window.document.body.querySelectorAll("[href]")) {
      assert.ok(!(link.getAttribute("href") ?? "").includes(TOKEN), "a link on the page carries the token");
    }
    assert.equal(ui.dom.window.document.body.innerHTML.includes(TOKEN), false, "the token is rendered into the page");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }

  // The destination the provider emails is built from the deployment
  // origin and a constant marker alone: its builder takes nothing else.
  const signIn = readFileSync(join(SRC, "lib", "auth", "invitation-sign-in.ts"), "utf8");
  const builder = signIn.match(/export function invitationCallbackUrl\(\s*(\w+):\s*string\s*\)/);
  assert.ok(builder, "no builder for the emailed link's destination that takes the origin alone");
  assert.equal(builder[1], "origin", "the emailed link's destination is built from more than the origin");
  const callback = readFileSync(join(SRC, "lib", "auth", "callback.ts"), "utf8");
  assert.match(callback, /readPendingInvitation\(/, "the callback does not read the invitation from its cookie");
  assert.doesNotMatch(callback, /input\.next[^\n]*invite/, "the callback builds the invitation's address from `next`");
});
