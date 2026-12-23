// WO-10 AC-3 — after sign-in: accept once, record consent, land on the
// project; a refusal is the generic refusal and names nothing.
//
// Contract:
//   - after a code is verified the page calls the accept endpoint once,
//     then records consent through the consent endpoint, then replaces
//     the address bar with `/p/{projectId}` — in that order, and with no
//     other state-changing call
//   - the consent recorded names the backend's own notice version
//   - a refusal from accept or consents shows the generic refusal text
//     with the request id, reveals nothing about which condition failed
//     (the backend's own message is never shown) and lands nowhere
//   - a visitor who already holds a session is accepted without a code,
//     and on a fresh invitation only after consent
//   - the server's word stands: a 401, a refusal or a project id that is
//     not one each send the browser nowhere it did not choose
//
// Every journey runs through the real bridge and the real sign-in route
// cores, in process.

import { test } from "node:test";
import assert from "node:assert/strict";
import * as React from "react";

import { STORAGE_KEY, plantVerifiedSession, quietConsole } from "./wo08_helpers";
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
  backendError,
  jsonResponse,
  aPreview,
  TOKEN,
  INVITED_EMAIL,
  PROJECT_ID,
  type Ui,
  type TestApp,
} from "./wo10_helpers";

const ACCEPT = "/api/v1/invitations/accept";
const CONSENTS = "/api/v1/consents";
const VERIFY_PATH = "/api/auth/invitation-verify";
const CODE = "123456";

/** The component under test, loaded inside each test (red first). */
async function screen(): Promise<
  typeof import("../src/components/client/invitation-screen").InvitationFlow
> {
  const screen = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-3: the invitation screen",
  );
  return screen.InvitationFlow;
}

/** A navigation spy: records where the page wanted to go. */
function navigation(): { replaced: string[]; replace: (href: string) => void } {
  const replaced: string[] = [];
  return { replaced, replace: (href: string) => { replaced.push(href); } };
}

/** Open the invitation page, as the route renders it for a browser. */
async function openInvitation(
  app: TestApp,
  init: { hasSession?: boolean } = {},
): Promise<{ ui: Ui; nav: ReturnType<typeof navigation> }> {
  const nav = navigation();
  const ui = await renderUi(
    React.createElement(await screen(), {
      token: TOKEN,
      hasSession: init.hasSession ?? false,
      replace: nav.replace,
      fetchImpl: app.fetch,
    }),
    `https://app.test/invite/${TOKEN}`,
  );
  return { ui, nav };
}

/** The invitation copy, read inside the test (the dictionary is data). */
async function copy(): Promise<ReturnType<typeof import("../src/i18n").getDictionary>["invite"]> {
  const dictionary = (await import("../src/i18n")).getDictionary("en");
  assert.ok(dictionary.invite, "WO-10: the invitation page has no dictionary file yet (src/i18n/en/invite.ts, composed by the index)");
  return dictionary.invite;
}

/** Give consent and ask for the code. */
async function requestCode(ui: Ui, t: Awaited<ReturnType<typeof copy>>): Promise<void> {
  const body = ui.dom.window.document.body;
  await React.act(async () => {
    click(ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
  });
  await settle();
  await React.act(async () => {
    click(ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
  });
  await settle();
}

/** Type the code and submit it, `times` times in the same tick. */
async function submitCode(ui: Ui, times = 1): Promise<void> {
  const codeInput = ui.dom.window.document.body.querySelector("input[autocomplete='one-time-code']") as HTMLInputElement;
  assert.ok(codeInput, "no code entry to submit");
  const form = codeInput.closest("form") as HTMLFormElement;
  await React.act(async () => {
    setInputValue(ui.dom, codeInput, CODE);
    for (let index = 0; index < times; index += 1) submitForm(ui.dom, form);
  });
  await settle();
}

/** Click the one button whose text is `text`. */
async function press(ui: Ui, text: string): Promise<void> {
  const target = buttonByText(ui.dom.window.document.body, text);
  assert.ok(target, `no button "${text}"`);
  await React.act(async () => {
    click(ui.dom, target as HTMLButtonElement);
  });
  await settle();
}

/** The browser calls that change state, as `METHOD path`, in order. */
function stateChanges(app: TestApp): string[] {
  return app.browserCalls.filter((call) => call.method !== "GET").map((call) => `${call.method} ${call.path}`);
}

test("after the code is verified the page accepts once, records consent, and replaces the address bar with the project", async () => {
  const restoreConsole = quietConsole();
  const app = createApp();
  const { ui, nav } = await openInvitation(app);
  try {
    const t = await copy();
    await requestCode(ui, t);
    assert.deepEqual(nav.replaced, [], "the page navigated before sign-in");
    await submitCode(ui);

    // The journey, in order: preview, code, verify, accept, consent —
    // and nothing else that changes state.
    assert.deepEqual(stateChanges(app), [
      "POST /api/v1/invitations/preview",
      "POST /api/auth/invitation-code",
      "POST /api/auth/invitation-verify",
      `POST ${ACCEPT}`,
      `POST ${CONSENTS}`,
    ]);

    // Accept once, with the token alone and the verified session.
    const accepts = callsTo(app.backendCalls, ACCEPT);
    assert.equal(accepts.length, 1, `accept was called ${accepts.length} times`);
    assert.deepEqual(accepts[0]?.body, { token: TOKEN });
    assert.equal(accepts[0]?.headers.get("authorization")?.startsWith("Bearer "), true, "accept was not called with the verified session");

    // Consent once, for the accepted project and the backend's notice
    // version, with no user id of the page's choosing.
    const consents = callsTo(app.backendCalls, CONSENTS);
    assert.equal(consents.length, 1, `consent was called ${consents.length} times`);
    const consentBody = consents[0]?.body as Record<string, unknown>;
    assert.deepEqual(Object.keys(consentBody).sort(), ["notice_version", "project_id"]);
    assert.equal(consentBody.project_id, PROJECT_ID, "consent was not recorded for the accepted project");
    assert.equal(consentBody.notice_version, 1);

    // Then, and only then, the address bar loses the token.
    assert.deepEqual(nav.replaced, [`/p/${PROJECT_ID}`], "the page did not land on the project URL alone");
    assert.deepEqual(
      app.browserCalls.map((call) => call.path),
      ["/api/v1/invitations/preview", "/api/auth/invitation-code", VERIFY_PATH, ACCEPT, CONSENTS],
      "the page made a call the journey does not name",
    );
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("the consent the page records names the backend's own notice version", async () => {
  const { readFileSync } = await import("node:fs");
  const { join } = await import("node:path");
  const backend = readFileSync(join(import.meta.dirname, "..", "..", "backend", "app", "api", "v1", "consents.py"), "utf8");
  const pinned = backend.match(/PRIVACY_NOTICE_VERSION(?::\s*Final)?\s*=\s*(\d+)/);
  assert.ok(pinned?.[1], "the backend's consent route no longer pins PRIVACY_NOTICE_VERSION");
  const { PRIVACY_NOTICE_VERSION } = await load<typeof import("../src/lib/api/invitation")>(
    "../src/lib/api/invitation",
    "WO-10 AC-3: the browser's invitation calls",
  );
  assert.equal(PRIVACY_NOTICE_VERSION, Number(pinned[1]), "the page records consent to a version the backend does not serve");
  assert.equal(PRIVACY_NOTICE_VERSION, 1);
});

test("a refusal from accept shows the generic refusal with the request id, records no consent and lands nowhere", async () => {
  const restoreConsole = quietConsole();
  // Truths that may hide behind the backend's refusals. The page must not
  // be able to tell them apart, so each is fed its own message and code.
  const answers: Array<[name: string, status: number, code: string, message: string]> = [
    ["the generic 403", 403, "forbidden", "The invitation cannot be accepted."],
    ["wrong address", 403, "forbidden", "the mailbox is not the invited one"],
    ["someone else's acceptance", 403, "forbidden", "another account accepted this"],
    ["unknown", 404, "not_found", "No such invitation."],
    ["malformed", 422, "validation_error", "bad token"],
  ];
  for (const [name, status, code, message] of answers) {
    const app = createApp({ backend: { accept: () => backendError(status, code, message) } });
    const { ui, nav } = await openInvitation(app);
    try {
      const t = await copy();
      await requestCode(ui, t);
      await submitCode(ui);
      const text = pageText(ui.dom.window.document);
      assert.ok(text.includes(t.refused.replace("{requestId}", "req-backend-1")), `${name}: no generic refusal`);
      assert.ok(!text.includes(message), `${name}: the page shows the backend's message`);
      assert.ok(!text.includes(code), `${name}: the page shows the backend's error code`);
      assert.deepEqual(nav.replaced, [], `${name}: a refused acceptance navigated`);
      assert.ok(ui.dom.window.document.querySelector("[role='alert']"), `${name}: the refusal is not announced`);
      assert.ok(!text.includes(INVITED_EMAIL), `${name}: the refusal carries the address`);
    } finally {
      await ui.unmount();
      ui.restore();
      app.restore();
    }
  }
  restoreConsole();
});

test("a refusal from consents shows the generic refusal and lands nowhere; retry completes without accepting anything new", async () => {
  const restoreConsole = quietConsole();
  let refusing = true;
  const app = createApp({
    backend: {
      consent: () => (refusing ? backendError(403, "forbidden", "This route is for project members.") : jsonResponse(201, { id: "c-1" })),
    },
  });
  const { ui, nav } = await openInvitation(app);
  try {
    const t = await copy();
    await requestCode(ui, t);
    await submitCode(ui);
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.refused.replace("{requestId}", "req-backend-1")), "no generic refusal when consent is refused");
    assert.ok(!text.includes("project members"), "the page showed the backend's message");
    assert.deepEqual(nav.replaced, [], "a refused consent navigated");
    assert.equal(callsTo(app.backendCalls, ACCEPT).length, 1, "a refused consent accepted again");

    // The way forward is to try again: the repeat acceptance answers for
    // the same person and writes nothing new, and the journey completes.
    refusing = false;
    await press(ui, t.retry);
    assert.deepEqual(
      callsTo(app.backendCalls, ACCEPT).map((call) => call.body),
      [{ token: TOKEN }, { token: TOKEN }],
      "the retry did not repeat the idempotent acceptance",
    );
    assert.equal(callsTo(app.backendCalls, CONSENTS).length, 2, "the retry did not record consent");
    assert.deepEqual(nav.replaced, [`/p/${PROJECT_ID}`]);
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("a backend that cannot be asked while accepting is not called a refusal: it says so, and retry completes", async () => {
  const restoreConsole = quietConsole();
  let down = true;
  const app = createApp({
    backend: {
      accept: () => {
        if (down) throw new Error("connection refused");
        return jsonResponse(200, { project_id: PROJECT_ID });
      },
    },
  });
  const { ui, nav } = await openInvitation(app);
  try {
    const t = await copy();
    await requestCode(ui, t);
    await submitCode(ui);
    const text = pageText(ui.dom.window.document);
    // The bridge made the request id up; the words around it are the copy's.
    assert.ok(text.includes(t.acceptUnavailable.split("{requestId}")[0] ?? ""), "an unreachable backend was not reported as one");
    assert.ok(!text.includes("{requestId}"), "the message shows its own template");
    assert.ok(!text.includes(t.refused.replace("{requestId}", "req-backend-1")), "an outage was called a refusal");
    assert.deepEqual(nav.replaced, []);
    down = false;
    await press(ui, t.retry);
    assert.deepEqual(nav.replaced, [`/p/${PROJECT_ID}`], "retry after an outage did not complete");
    assert.equal(callsTo(app.backendCalls, CONSENTS).length, 1);
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("the server's word stands: a session it refuses sends the person back to the code, never forward", async () => {
  const restoreConsole = quietConsole();
  const app = createApp({
    backend: { accept: () => jsonResponse(401, { error: { code: "unauthorized", message: "expired" }, request_id: "req-backend-1" }, { "WWW-Authenticate": "Bearer" }) },
  });
  const { ui, nav } = await openInvitation(app);
  try {
    const t = await copy();
    await requestCode(ui, t);
    await submitCode(ui);
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.sessionEnded), "a refused session was not reported as ended");
    assert.equal(callsTo(app.backendCalls, CONSENTS).length, 0, "consent was recorded for a session the server refused");
    assert.deepEqual(nav.replaced, [], "a refused session navigated");
    assert.ok(buttonByText(ui.dom.window.document.body, t.sendCode), "no way to ask for a new code");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("a visitor who already holds a session is accepted without a code; a fresh invitation only after consent", async () => {
  const restoreConsole = quietConsole();

  // A fresh invitation and a live session: nothing happens until the box
  // is ticked and the person continues.
  const fresh = createApp();
  await plantVerifiedSession(fresh.store);
  const first = await openInvitation(fresh, { hasSession: true });
  try {
    const t = await copy();
    await settle();
    assert.deepEqual(stateChanges(fresh), ["POST /api/v1/invitations/preview"], "a signed-in visitor's fresh invitation was accepted on sight");
    const body = first.ui.dom.window.document.body;
    const checkbox = body.querySelector("input[type='checkbox']") as HTMLInputElement | null;
    assert.ok(checkbox, "a signed-in visitor on a fresh invitation is asked for no consent");
    assert.equal(buttonByText(body, t.continueLabel)?.disabled, true, "the way on is open before consent");
    await React.act(async () => {
      click(first.ui.dom, checkbox as HTMLInputElement);
    });
    assert.equal(buttonByText(body, t.continueLabel)?.disabled, false);
    await press(first.ui, t.continueLabel);
    assert.deepEqual(stateChanges(fresh), ["POST /api/v1/invitations/preview", `POST ${ACCEPT}`, `POST ${CONSENTS}`], "a signed-in visitor asked for a code, or something else changed state");
    assert.deepEqual(first.nav.replaced, [`/p/${PROJECT_ID}`]);
  } finally {
    await first.ui.unmount();
    first.ui.restore();
    fresh.restore();
  }

  // The way back: an accepted invitation and a live session is signed
  // straight through — no code, and no box. Nobody agreed to anything on
  // this visit, so no consent is recorded in their name: the notice may
  // have changed since they last saw it.
  const returning = createApp({ backend: { preview: () => jsonResponse(200, aPreview("used")) } });
  await plantVerifiedSession(returning.store);
  const second = await openInvitation(returning, { hasSession: true });
  try {
    await settle();
    await settle();
    assert.deepEqual(stateChanges(returning), ["POST /api/v1/invitations/preview", `POST ${ACCEPT}`], "the way back asked for a code, or recorded a consent nobody gave");
    assert.equal(second.ui.dom.window.document.body.querySelectorAll("input").length, 0, "the way back asks for input");
    assert.deepEqual(second.nav.replaced, [`/p/${PROJECT_ID}`]);
  } finally {
    await second.ui.unmount();
    second.ui.restore();
    returning.restore();
  }
  restoreConsole();
});

test("a session cookie that is not a session is not trusted: the server is asked, and its word stands", async () => {
  const restoreConsole = quietConsole();
  // The page is told a session cookie exists, but the server refuses it.
  const app = createApp();
  app.store.jar.set(STORAGE_KEY, "not-a-session");
  const { ui, nav } = await openInvitation(app, { hasSession: true });
  try {
    const t = await copy();
    const body = ui.dom.window.document.body;
    await React.act(async () => {
      click(ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
    });
    await press(ui, t.continueLabel);
    assert.equal(callsTo(app.backendCalls, ACCEPT).length, 0, "a forged session reached the backend's acceptance route");
    assert.deepEqual(nav.replaced, [], "a forged session navigated");
    assert.ok(pageText(ui.dom.window.document).includes(t.sessionEnded), "a refused cookie was not reported as an ended session");
    assert.ok(buttonByText(body, t.sendCode), "no way to sign in after a refused cookie");
    assert.equal(app.providerCalls.length, 0, "a code was sent without the person asking");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("a double submit verifies once and accepts once", async () => {
  const restoreConsole = quietConsole();
  const app = createApp();
  const { ui, nav } = await openInvitation(app);
  try {
    const t = await copy();
    await requestCode(ui, t);
    await submitCode(ui, 2);
    assert.equal(callsTo(app.browserCalls, VERIFY_PATH).length, 1, "a double submit verified the code twice");
    assert.equal(callsTo(app.backendCalls, ACCEPT).length, 1, "a double submit accepted twice");
    assert.equal(callsTo(app.backendCalls, CONSENTS).length, 1);
    assert.deepEqual(nav.replaced, [`/p/${PROJECT_ID}`]);
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("nothing the backend says can steer the browser off the project route", async () => {
  const restoreConsole = quietConsole();
  const t = await copy();
  for (const hostile of ["../../admin", "//evil.example", "https://evil.example/p/x", "", "p2222", `${PROJECT_ID}?x=1`, `${PROJECT_ID}#${TOKEN}`]) {
    const app = createApp({ backend: { accept: () => jsonResponse(200, { project_id: hostile }) } });
    await plantVerifiedSession(app.store);
    const { ui, nav } = await openInvitation(app, { hasSession: true });
    try {
      const t2 = await copy();
      await settle();
      await React.act(async () => {
        click(ui.dom, ui.dom.window.document.body.querySelector("input[type='checkbox']") as HTMLInputElement);
      });
      await press(ui, t2.continueLabel);
      assert.deepEqual(nav.replaced, [], `project id ${hostile} steered the browser`);
      assert.equal(callsTo(app.backendCalls, CONSENTS).length, 0, "consent was recorded for a project id that is not one");
      assert.ok(pageText(ui.dom.window.document).includes(t.refusedNoId), `no refusal for project id ${hostile}`);
    } finally {
      await ui.unmount();
      ui.restore();
      app.restore();
    }
  }
  restoreConsole();
});

test("the refusal copy and the code copy are not each other, and every template quotes its placeholders exactly", async () => {
  const t = await copy();
  assert.notEqual(t.refused, t.codeRejected);
  assert.notEqual(t.refused, t.acceptUnavailable);
  assert.notEqual(t.refused, t.refusedNoId);
  assert.notEqual(t.codeRejected, t.codeNotSent);
  assert.equal((t.refused.match(/\{requestId\}/g) ?? []).length, 1, "the refusal quotes no single request id");
  assert.equal((t.acceptUnavailable.match(/\{requestId\}/g) ?? []).length, 1);
  for (const template of [t.codeRejected, t.codeNotSent, t.sessionEnded, t.expiredTitle, t.usedBody, t.refusedNoId]) {
    assert.doesNotMatch(template, /\{[a-zA-Z]/, `${template} keeps a placeholder`);
  }
  for (const template of [t.rateLimitedBody, t.codeSentBody, t.resendIn, t.contactHint]) {
    assert.match(template, /\{[a-zA-Z]+\}/, `${template} interpolates nothing`);
  }
});

test("an accepted invitation signed in to by code records no consent the person did not give", async () => {
  const restoreConsole = quietConsole();
  const app = createApp({ backend: { preview: () => jsonResponse(200, aPreview("used")) } });
  const { ui, nav } = await openInvitation(app);
  try {
    const t = await copy();
    await press(ui, t.sendCode);
    await submitCode(ui);
    assert.equal(callsTo(app.backendCalls, ACCEPT).length, 1);
    assert.equal(callsTo(app.backendCalls, CONSENTS).length, 0, "a consent was recorded for a notice nobody was shown");
    assert.deepEqual(nav.replaced, [`/p/${PROJECT_ID}`]);
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("a session that ended on the way back is not turned into a consent", async () => {
  const restoreConsole = quietConsole();
  let refused = true;
  const app = createApp({
    backend: {
      preview: () => jsonResponse(200, aPreview("used")),
      accept: () => (refused ? backendError(401, "unauthorized", "expired") : jsonResponse(200, { project_id: PROJECT_ID })),
    },
  });
  await plantVerifiedSession(app.store);
  const { ui, nav } = await openInvitation(app, { hasSession: true });
  try {
    const t = await copy();
    await settle();
    assert.ok(pageText(ui.dom.window.document).includes(t.sessionEnded));
    refused = false;
    await press(ui, t.sendCode);
    await submitCode(ui);
    assert.deepEqual(nav.replaced, [`/p/${PROJECT_ID}`]);
    assert.equal(callsTo(app.backendCalls, CONSENTS).length, 0, "an ended session ticked the box for the person");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});

test("someone signed in as another person can still ask for the invited address's code", async () => {
  const restoreConsole = quietConsole();
  let wrongPerson = true;
  const app = createApp({
    backend: { accept: () => (wrongPerson ? backendError(403, "forbidden", "refused") : jsonResponse(200, { project_id: PROJECT_ID })) },
  });
  await plantVerifiedSession(app.store);
  const { ui, nav } = await openInvitation(app, { hasSession: true });
  try {
    const t = await copy();
    await React.act(async () => {
      click(ui.dom, ui.dom.window.document.body.querySelector("input[type='checkbox']") as HTMLInputElement);
    });
    await press(ui, t.continueLabel);
    assert.ok(pageText(ui.dom.window.document).includes(t.refused.replace("{requestId}", "req-backend-1")));
    // The refusal does not say why; the way on is the invited mailbox.
    await press(ui, t.sendCode);
    wrongPerson = false;
    await submitCode(ui);
    assert.deepEqual(nav.replaced, [`/p/${PROJECT_ID}`], "the invited person could not get past someone else's session");
    assert.equal(callsTo(app.backendCalls, CONSENTS).length, 1);
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
    restoreConsole();
  }
});
