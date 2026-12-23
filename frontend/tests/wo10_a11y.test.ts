// WO-10 AC-6 — both pages pass axe-core and work at 360 px; the code
// input is one field with `autocomplete="one-time-code"`, a numeric
// input mode and a clear label.
//
// Contract:
//   - every designed state of the invitation page, and the landing, has
//     no serious or critical axe-core violation
//   - every control has a programmatically associated name
//   - the code input is one field: `autocomplete="one-time-code"`,
//     `inputmode="numeric"`, a label of its own, six digits at most, and
//     there is no field an address could be typed into
//   - accessibility is behaviour: focus moves to the code when the code
//     entry opens, to the consent box when it is the problem and to a
//     message when the journey stops; errors are announced where the
//     person is looking, through `role="alert"` and `aria-describedby`
//   - 360 px: nothing on either page forces a width wider than a small
//     phone, long values may wrap, targets are large enough, and the
//     scrollable notice is a focusable region
//
// axe-core's own documentation: `color-contrast` and `link-in-text-block`
// do not work under jsdom and are disabled by the harness. jsdom lays
// nothing out, so the 360 px checks here are structural: widths, wraps
// and hit areas are asserted from the classes the pages render. The
// laid-out page is measured in a real browser, separately.

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import * as ReactDOMServer from "react-dom/server";
import * as React from "react";

import { plantVerifiedSession, quietConsole } from "./wo08_helpers";
import {
  createApp,
  load,
  renderUi,
  click,
  buttonByText,
  setInputValue,
  submitForm,
  settle,
  axeSeriousAndCritical,
  pageText,
  unlabelledControls,
  hasFocus,
  backendError,
  jsonResponse,
  providerError,
  resendTooSoon,
  offlineFetch,
  aPreview,
  TOKEN,
  INVITED_EMAIL,
  MASKED_EMAIL,
  ORGANISATION_NAME,
  type Ui,
  type TestApp,
} from "./wo10_helpers";

const CODE = "123456";

/** How many main landmarks one source file renders. */
function mainsIn(...path: string[]): number {
  return (readFileSync(join(import.meta.dirname, "..", "src", ...path), "utf8").match(/<main\b/g) ?? []).length;
}

type Flow = typeof import("../src/components/client/invitation-screen").InvitationFlow;
type Copy = ReturnType<typeof import("../src/i18n").getDictionary>["invite"];

/** The component under test, loaded inside each test (red first). */
async function screen(): Promise<Flow> {
  const screen = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-6: the invitation screen",
  );
  return screen.InvitationFlow;
}

/** The invitation copy, read inside the test (the dictionary is data). */
async function copy(): Promise<Copy> {
  const dictionary = (await import("../src/i18n")).getDictionary("en");
  assert.ok(dictionary.invite, "WO-10: the invitation page has no dictionary file yet (src/i18n/en/invite.ts, composed by the index)");
  return dictionary.invite;
}

/** An opened page. */
interface Opened {
  ui: Ui;
  app: TestApp;
}

/** Open the invitation page on one backend and provider. */
async function openPage(
  setup: Parameters<typeof createApp>[0] = {},
  init: { hasSession?: boolean; fetchImpl?: typeof globalThis.fetch } = {},
): Promise<Opened> {
  const app = createApp(setup);
  if (init.hasSession) await plantVerifiedSession(app.store);
  const ui = await renderUi(
    React.createElement(await screen(), { token: TOKEN, hasSession: init.hasSession ?? false, replace: () => undefined, fetchImpl: init.fetchImpl ?? app.fetch }),
    `https://app.test/invite/${TOKEN}`,
  );
  return { ui, app };
}

/** Close an opened page. */
async function closePage(opened: Opened): Promise<void> {
  await opened.ui.unmount();
  opened.ui.restore();
  opened.app.restore();
}

/** Give consent and ask for the code. */
async function requestCode(opened: Opened, t: Copy): Promise<void> {
  const body = opened.ui.dom.window.document.body;
  await React.act(async () => {
    click(opened.ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
  });
  await settle();
  await React.act(async () => {
    click(opened.ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
  });
  await settle();
}

/** Type a code and submit it. */
async function submitCode(opened: Opened, code = CODE): Promise<void> {
  const codeInput = opened.ui.dom.window.document.body.querySelector("input[autocomplete='one-time-code']") as HTMLInputElement;
  assert.ok(codeInput, "no code entry");
  await React.act(async () => {
    setInputValue(opened.ui.dom, codeInput, code);
    submitForm(opened.ui.dom, codeInput.closest("form") as HTMLFormElement);
  });
  await settle();
}

/** How to reach one designed state of the invitation page. */
interface StateRecipe {
  name: string;
  setup?: Parameters<typeof createApp>[0];
  init?: { hasSession?: boolean; fetchImpl?: typeof globalThis.fetch };
  drive?: (opened: Opened, t: Copy) => Promise<void>;
}

/** Every state a client can meet on the invitation page. */
const STATES: StateRecipe[] = [
  { name: "loading", setup: { backend: { preview: () => new Promise<Response>(() => undefined) } } },
  { name: "valid" },
  { name: "used", setup: { backend: { preview: () => jsonResponse(200, aPreview("used")) } } },
  { name: "expired", setup: { backend: { preview: () => jsonResponse(200, aPreview("expired")) } } },
  { name: "revoked", setup: { backend: { preview: () => jsonResponse(200, aPreview("revoked")) } } },
  { name: "unknown link", setup: { backend: { preview: () => backendError(404, "not_found", "No such invitation.") } } },
  { name: "offline", init: { fetchImpl: offlineFetch } },
  { name: "unavailable", setup: { backend: { preview: () => backendError(503, "service_unavailable", "down") } } },
  { name: "busy", setup: { backend: { preview: () => backendError(429, "too_many_requests", "busy", 37) } } },
  { name: "signed in, fresh invitation", init: { hasSession: true } },
  {
    name: "consent missing",
    drive: async (opened, t) => {
      await React.act(async () => {
        click(opened.ui.dom, buttonByText(opened.ui.dom.window.document.body, t.sendCode) as HTMLButtonElement);
      });
      await settle();
    },
  },
  { name: "code entry", drive: async (opened, t) => requestCode(opened, t) },
  {
    name: "code rejected",
    setup: { provider: { verify: () => providerError(403, "otp_expired") } },
    drive: async (opened, t) => {
      await requestCode(opened, t);
      await submitCode(opened, "000000");
    },
  },
  {
    name: "rate limited",
    setup: { provider: { otp: () => resendTooSoon(41) } },
    drive: async (opened, t) => requestCode(opened, t),
  },
  {
    name: "acceptance refused",
    setup: { backend: { accept: () => backendError(403, "forbidden", "refused") } },
    drive: async (opened, t) => {
      await requestCode(opened, t);
      await submitCode(opened);
    },
  },
  {
    name: "consent refused",
    setup: { backend: { consent: () => backendError(403, "forbidden", "refused") } },
    drive: async (opened, t) => {
      await requestCode(opened, t);
      await submitCode(opened);
    },
  },
  {
    name: "session ended",
    setup: { backend: { accept: () => backendError(401, "unauthorized", "expired") } },
    drive: async (opened, t) => {
      await requestCode(opened, t);
      await submitCode(opened);
    },
  },
];

/** Visit every designed state, one page open at a time. */
async function withEveryState(visit: (name: string, opened: Opened, t: Copy) => Promise<void>): Promise<void> {
  const t = await copy();
  for (const recipe of STATES) {
    const opened = await openPage(recipe.setup, recipe.init);
    try {
      if (recipe.drive) await recipe.drive(opened, t);
      // The loading state is the one whose call is never answered.
      if (recipe.name !== "loading") await settle();
      assert.equal(opened.ui.dom.window.document.body.querySelectorAll("h1").length, recipe.name === "loading" ? 0 : 1, `the state "${recipe.name}" has not exactly one h1`);
      await visit(recipe.name, opened, t);
    } finally {
      await closePage(opened);
    }
  }
}

test("every designed state of the invitation page passes axe-core with no serious or critical violation", async () => {
  const restoreConsole = quietConsole();
  try {
    let visited = 0;
    await withEveryState(async (name, opened) => {
      visited += 1;
      assert.deepEqual(await axeSeriousAndCritical(opened.ui.dom), [], `serious or critical axe violations in the state "${name}"`);
    });
    assert.equal(visited, STATES.length);
    assert.ok(STATES.length >= 17, `only ${STATES.length} states are covered`);
  } finally {
    restoreConsole();
  }
});

test("every control on the invitation page, in every state, has a programmatically associated name", async () => {
  const restoreConsole = quietConsole();
  try {
    await withEveryState(async (name, opened) => {
      const document = opened.ui.dom.window.document;
      assert.deepEqual(unlabelledControls(document), [], `unlabelled control in the state "${name}"`);
      // Nothing hides a control from assistive technology while keeping
      // it operable.
      for (const control of document.querySelectorAll("button, input, a[href]")) {
        assert.notEqual(control.getAttribute("aria-hidden"), "true", `a control is hidden from assistive technology in "${name}"`);
        assert.equal((control.closest("[aria-hidden='true']")) === null, true, `a control sits inside a hidden subtree in "${name}"`);
      }
    });
  } finally {
    restoreConsole();
  }
});

test("the code input is one field: one-time-code autocomplete, a numeric input mode and a clear label", async () => {
  const restoreConsole = quietConsole();
  const opened = await openPage();
  try {
    const t = await copy();
    await requestCode(opened, t);
    const body = opened.ui.dom.window.document.body;
    const inputs = [...body.querySelectorAll("input")];
    const codeInputs = inputs.filter((input) => input.getAttribute("autocomplete") === "one-time-code");
    assert.equal(codeInputs.length, 1, `${codeInputs.length} code fields`);
    const code = codeInputs[0] as HTMLInputElement;

    // The three things the criterion names.
    assert.equal(code.getAttribute("autocomplete"), "one-time-code");
    assert.equal(code.getAttribute("inputmode"), "numeric");
    const label = code.labels?.[0];
    assert.ok(label, "the code field has no label");
    assert.equal((label.textContent ?? "").trim(), t.codeLabel, "the code field's label is not the dictionary's");
    assert.equal(label.getAttribute("for"), code.id, "the label is not bound to the field by its id");

    // One field, for six digits: a text field (a number field would drop
    // leading zeros), digits only on the keypad. No `maxlength`: a browser
    // cuts pasted text to it before the page can drop the spaces, and the
    // last digit goes with them.
    assert.equal(code.getAttribute("type"), "text", "a numeric type would drop a leading zero");
    assert.equal(code.getAttribute("maxlength"), null, "a pasted code with a space in it loses its last digit");
    for (const pasted of ["123 456", " 123456 ", "123-456", "1234567"]) {
      await React.act(async () => {
        setInputValue(opened.ui.dom, code, pasted);
      });
      assert.equal(code.value, "123456", `"${pasted}" was not read as the code`);
    }
    assert.equal(code.getAttribute("pattern"), "[0-9]*");
    assert.equal(code.getAttribute("spellcheck"), "false");

    // The hint is described, not a placeholder's afterthought.
    const described = (code.getAttribute("aria-describedby") ?? "").split(/\s+/).filter((id) => id !== "");
    assert.ok(described.length > 0, "the code field describes nothing");
    const describedText = described
      .map((id) => body.querySelector(`[id="${id}"]`)?.textContent ?? null)
      .filter((text): text is string => text !== null)
      .join(" ");
    assert.ok(describedText.includes(t.codeHint.replace("{maskedEmail}", MASKED_EMAIL)), "the code field does not describe the hint");

    // The code step shows that one field and no other: there is no field
    // an address could be typed into, and the address is never shown.
    assert.equal(inputs.length, 1, `the code step shows ${inputs.length} fields`);
    assert.equal(inputs.some((input) => input.getAttribute("type") === "email" || input.getAttribute("name") === "email"), false);
    assert.equal(body.innerHTML.includes(INVITED_EMAIL), false);
  } finally {
    await closePage(opened);
    restoreConsole();
  }
});

test("focus moves to the code when the code entry opens, and a wrong code is announced where the person is looking", async () => {
  const restoreConsole = quietConsole();
  const t = await copy();
  const opened = await openPage({ provider: { verify: () => providerError(403, "otp_expired") } });
  try {
    const body = opened.ui.dom.window.document.body;
    await requestCode(opened, t);

    // The code is asked for: focus follows the next thing to do, and the
    // step is announced politely for someone not watching.
    const code = body.querySelector("input[autocomplete='one-time-code']") as HTMLInputElement;
    assert.ok(code, "no code entry");
    assert.ok(hasFocus(opened.ui, code), "focus did not move to the code when the code entry opened");
    const status = [...body.querySelectorAll("[role='status'], [aria-live='polite']")].find((node) => (node.textContent ?? "").includes(t.codeSentTitle));
    assert.ok(status, "the code-sent step is not announced");

    // A wrong code: the field says so, the message is an alert, and the
    // field points at it. Focus stays with the field; the digits stay too.
    await submitCode(opened, "000000");
    assert.equal(code.getAttribute("aria-invalid"), "true", "the code field does not say its value was refused");
    const alert = [...body.querySelectorAll("[role='alert']")].find((node) => (node.textContent ?? "").includes(t.codeRejected));
    assert.ok(alert, "a refused code is not announced");
    assert.ok((code.getAttribute("aria-describedby") ?? "").split(/\s+/).includes(alert.id), "the code field does not point at the message");
    assert.ok(hasFocus(opened.ui, code), "a refused code moved focus away from the field");
    assert.equal(code.value, "000000", "a refused code was emptied");
  } finally {
    await closePage(opened);
    restoreConsole();
  }
});

test("focus moves to what needs the person: the consent box when it is the problem, the message when the journey stops", async () => {
  const restoreConsole = quietConsole();
  const t = await copy();

  // Sign-in tried without consent: the box is the problem.
  const consent = await openPage();
  try {
    const body = consent.ui.dom.window.document.body;
    const checkbox = body.querySelector("input[type='checkbox']") as HTMLInputElement;
    await React.act(async () => {
      click(consent.ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
    });
    await settle();
    assert.ok(hasFocus(consent.ui, checkbox), "focus did not move to the consent box");
    assert.equal(checkbox.getAttribute("aria-invalid"), "true");
    const alert = [...body.querySelectorAll("[role='alert']")].find((node) => (node.textContent ?? "").includes(t.consentRequired));
    assert.ok(alert, "the consent error is not announced");
    assert.ok((checkbox.getAttribute("aria-describedby") ?? "").split(/\s+/).includes(alert.id), "the consent box does not point at its message");
  } finally {
    await closePage(consent);
  }

  // After sign-in the journey stops at a message: focus lands on it,
  // where the request id and the way on are.
  const stops: Array<[string, Parameters<typeof createApp>[0], keyof Copy]> = [
    ["acceptance refused", { backend: { accept: () => backendError(403, "forbidden", "refused") } }, "refused"],
    ["backend unreachable", { backend: { accept: () => { throw new Error("connection refused"); } } }, "acceptUnavailable"],
    ["session ended", { backend: { accept: () => backendError(401, "unauthorized", "expired") } }, "sessionEnded"],
  ];
  for (const [name, setup, key] of stops) {
    const opened = await openPage(setup);
    try {
      await requestCode(opened, t);
      await submitCode(opened);
      // Where the bridge answers, it makes the request id up: the words before it.
      const expected = name === "backend unreachable" ? (t[key].split("{requestId}")[0] ?? "") : t[key].replace("{requestId}", "req-backend-1");
      const message = [...opened.ui.dom.window.document.body.querySelectorAll("[role='alert']")].find((node) => (node.textContent ?? "").includes(expected));
      assert.ok(message, `${name}: the message is not an alert`);
      const focused = opened.ui.dom.window.document.activeElement;
      assert.ok(focused !== null && message.contains(focused), `${name}: focus is not on the message`);
    } finally {
      await closePage(opened);
    }
  }
  restoreConsole();
});

test("the wait for a resend is a polite status, never an alarm, and the waiting control keeps its name", async () => {
  const restoreConsole = quietConsole();
  const opened = await openPage();
  try {
    const t = await copy();
    await requestCode(opened, t);
    const body = opened.ui.dom.window.document.body;
    const waitingName = t.resendIn.replace("{seconds}", "60");
    const resend = buttonByText(body, waitingName);
    assert.ok(resend, "no resend control once the code was sent");
    assert.equal(resend.disabled, true, "resend is offered inside the provider's window");
    // Nothing about waiting is an alert: an alarm every second is noise.
    const waiting = [...body.querySelectorAll("*")].filter((node) => node.getAttribute("role") === "alert");
    for (const node of waiting) {
      assert.equal((node.textContent ?? "").includes(t.resendIn.slice(0, 8)), false, "the countdown is an alert");
    }
  } finally {
    await closePage(opened);
    restoreConsole();
  }
});

test("360 px: nothing forces a wider page, long values may wrap, targets are large enough and the notice is a focusable region", async () => {
  const restoreConsole = quietConsole();
  const opened = await openPage();
  try {
    const body = opened.ui.dom.window.document.body;

    // No fixed width, and no minimum width wide enough to force a scroll
    // on a 360 px phone, anywhere on the page.
    for (const element of body.querySelectorAll("*")) {
      for (const token of (element.getAttribute("class") ?? "").split(/\s+/)) {
        assert.doesNotMatch(token, /^(?:min-)?w-\[/, `a fixed width class: ${token}`);
        const minimum = token.match(/^min-w-(\d+)$/);
        if (minimum?.[1] !== undefined) assert.ok(Number(minimum[1]) < 64, `a minimum width class wider than a phone: ${token}`);
      }
    }

    // Values that come from another system can be long: each may wrap.
    for (const value of [MASKED_EMAIL, ORGANISATION_NAME, "Warehouse reporting"]) {
      const holders = [...body.querySelectorAll("dd, dt, p, h1, h2, h3, span")].filter((node) => node.childElementCount === 0 && (node.textContent ?? "").trim() === value);
      assert.ok(holders.length > 0, `the value "${value}" is not rendered on its own`);
      for (const node of holders) {
        assert.match(node.getAttribute("class") ?? "", /\bbreak-words\b/, `"${value}" cannot wrap`);
      }
    }

    // Every target is at least 24 CSS px high, the WCAG 2.2 minimum: the
    // primitives' heights, or a minimum height on the row that receives
    // the tap for a small control.
    for (const control of body.querySelectorAll("button, a[href], input")) {
      const chain = [control, control.parentElement, control.closest("label")].filter((node): node is Element => node !== null);
      const classes = chain.map((node) => node.getAttribute("class") ?? "").join(" ");
      assert.match(classes, /\b(?:h|min-h)-(?:[6-9]|1\d|2\d|full)\b/, `a target under 24 px: <${control.tagName.toLowerCase()}>`);
    }

    // The privacy notice is a scrollable region: it can be scrolled from
    // the keyboard, and it is named.
    const notice = body.querySelector("[data-privacy-notice]");
    assert.ok(notice, "no privacy notice region");
    assert.equal(notice.getAttribute("tabindex"), "0", "the notice region cannot be scrolled from the keyboard");
    assert.match(notice.getAttribute("class") ?? "", /\boverflow-y-auto\b/, "the notice region does not scroll");
    const labelledBy = notice.getAttribute("aria-labelledby");
    assert.ok(labelledBy !== null && body.querySelector(`[id="${labelledBy}"]`) !== null, "the notice region has no name");

    // One main landmark — the route's, around the screen — and one
    // heading of the first rank.
    assert.equal(body.querySelectorAll("main").length, 0, "the screen brings a second main landmark");
    assert.equal(mainsIn("app", "invite", "[token]", "page.tsx"), 1, "the page is not one main landmark");
    assert.equal(body.querySelectorAll("h1").length, 1, "the page has not exactly one h1");

    // The masked address is on the page; the address is not.
    const text = pageText(opened.ui.dom.window.document);
    assert.ok(text.includes(MASKED_EMAIL));
    assert.equal(text.includes(INVITED_EMAIL), false);
  } finally {
    await closePage(opened);
    restoreConsole();
  }
});

test("the landing passes axe-core, names its controls and fits 360 px", async () => {
  const { OnboardingLanding } = await load<typeof import("../src/components/client/onboarding-landing")>(
    "../src/components/client/onboarding-landing",
    "WO-10 AC-6: the onboarding landing",
  );
  const t = (await import("../src/i18n")).getDictionary("en").landing;
  const longTitle = "A very long project title that goes on and on and on";
  const ui = await renderUi(React.createElement(OnboardingLanding, { projectTitle: longTitle }), "https://app.test/p/x");
  try {
    const body = ui.dom.window.document.body;
    assert.deepEqual(await axeSeriousAndCritical(ui.dom), [], "serious or critical axe violations on the landing");
    assert.deepEqual(unlabelledControls(ui.dom.window.document), [], "unlabelled control on the landing");
    assert.equal(body.querySelectorAll("main").length, 0, "the landing brings a second main landmark");
    assert.equal(mainsIn("components", "shell", "gated-shell.tsx"), 1, "the shell around the landing is not one main landmark");
    assert.equal(body.querySelectorAll("h1").length, 1, "the landing has not exactly one h1");

    // The progress summary is named for assistive technology.
    const bar = body.querySelector("[role='progressbar']");
    assert.ok(bar, "no progress bar");
    assert.ok((bar.getAttribute("aria-label") ?? bar.getAttribute("aria-labelledby") ?? "") !== "", "the progress bar has no name");
    assert.equal(bar.getAttribute("aria-valuemin"), "0");
    assert.equal(bar.getAttribute("aria-valuenow"), "0");

    // Nothing forces a width wider than a phone.
    for (const element of body.querySelectorAll("*")) {
      for (const token of (element.getAttribute("class") ?? "").split(/\s+/)) {
        assert.doesNotMatch(token, /^(?:min-)?w-\[/, `a fixed width class on the landing: ${token}`);
      }
    }

    // A long project title may wrap; every target is large enough.
    const title = [...body.querySelectorAll("h1, h2, p")].find((node) => node.childElementCount === 0 && (node.textContent ?? "").includes(longTitle));
    assert.ok(title, "the long project title is not rendered");
    assert.match(title.getAttribute("class") ?? "", /\bbreak-words\b/, "the project title cannot wrap");
    for (const control of body.querySelectorAll("button, a[href]")) {
      assert.match(control.getAttribute("class") ?? "", /\bh-(?:10|11)\b/, "a target under 24 px on the landing");
    }

    // The same page statically: the text option is a named button, and
    // the landing has no field.
    const option = buttonByText(body, t.textOption);
    assert.ok(option, "no text option");
    const html = ReactDOMServer.renderToStaticMarkup(React.createElement(OnboardingLanding, { projectTitle: "Warehouse reporting" }));
    assert.ok(html.includes(t.textOption));
    assert.equal(html.includes("<input"), false, "the landing has a field");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});
