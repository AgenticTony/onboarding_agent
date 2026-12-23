// WO-10 AC-1 — the invitation page: what a link opens.
//
// Contract:
//   - a valid invitation shows the project title, the organisation name
//     and the masked email from the preview endpoint, the privacy notice
//     and a required consent checkbox; nothing is sent until consent
//   - an expired or a revoked invitation shows a specific message with a
//     contact hint and no sign-in control at all
//   - a used invitation says it has already been accepted and still
//     offers sign-in, because the link is how that person comes back
//   - the page never receives the address: only the masked form is ever
//     rendered, and there is no field an address could be typed into
//   - an unknown link, a service that cannot be asked and a busy one are
//     designed states, each with its own copy

import { test } from "node:test";
import assert from "node:assert/strict";
import * as React from "react";

import {
  createApp,
  renderUi,
  click,
  buttonByText,
  jsonResponse,
  backendError,
  offlineFetch,
  load,
  callsTo,
  pageText,
  settle,
  aPreview,
  TOKEN,
  INVITED_EMAIL,
  MASKED_EMAIL,
  PROJECT_TITLE,
  ORGANISATION_NAME,
  type Ui,
} from "./wo10_helpers";

const PAGE_URL = `https://app.test/invite/${TOKEN}`;

/** The component under test, loaded inside each test (red first). */
async function screen(): Promise<
  typeof import("../src/components/client/invitation-screen").InvitationFlow
> {
  const screen = await load<typeof import("../src/components/client/invitation-screen")>(
    "../src/components/client/invitation-screen",
    "WO-10 AC-1: the invitation screen",
  );
  return screen.InvitationFlow;
}

/** Render the invitation page the way the route renders it. */
async function openInvitation(
  fetchImpl: typeof globalThis.fetch,
  init: { token?: string; hasSession?: boolean; replace?: (href: string) => void } = {},
): Promise<Ui> {
  return renderUi(
    React.createElement(await screen(), {
      token: init.token ?? TOKEN,
      hasSession: init.hasSession ?? false,
      replace: init.replace ?? (() => undefined),
      fetchImpl,
    }),
    PAGE_URL,
  );
}

/** The invitation copy, read inside the test (the dictionary is data). */
async function copy(): Promise<ReturnType<typeof import("../src/i18n").getDictionary>["invite"]> {
  const dictionary = (await import("../src/i18n")).getDictionary("en");
  assert.ok(dictionary.invite, "WO-10: the invitation page has no dictionary file yet (src/i18n/en/invite.ts, composed by the index)");
  return dictionary.invite;
}

test("a valid invitation shows who is asking, for whom, the privacy notice and a required consent checkbox", async () => {
  const app = createApp();
  const ui = await openInvitation(app.fetch);
  try {
    const { getDictionary } = await import("../src/i18n");
    const t = getDictionary("en").invite;
    const body = ui.dom.window.document.body;
    const text = pageText(ui.dom.window.document);

    // Who is asking, and for whom: the preview's three fields.
    assert.ok(text.includes(PROJECT_TITLE), "the project title is not shown");
    assert.ok(text.includes(ORGANISATION_NAME), "the organisation name is not shown");
    assert.ok(text.includes(MASKED_EMAIL), "the masked email is not shown");
    assert.ok(!text.includes(INVITED_EMAIL), "the whole address reached the page");

    // The privacy notice, whole: every heading and every paragraph.
    const notice = getDictionary("en").privacyNotice;
    assert.ok(notice.sections.length >= 5, "the notice has no sections to show");
    for (const section of notice.sections) {
      assert.ok(text.includes(section.heading), `the notice's heading "${section.heading}" is not shown`);
      for (const block of section.blocks) {
        const lines = block.kind === "paragraph" ? [block.text] : block.items;
        for (const line of lines) {
          assert.ok(text.includes(line), `a notice paragraph is not shown: "${line.slice(0, 40)}…"`);
        }
      }
    }

    // The consent checkbox: required, and labelled by its own text.
    const checkbox = body.querySelector("input[type='checkbox']") as HTMLInputElement | null;
    assert.ok(checkbox, "no consent checkbox");
    assert.ok(checkbox?.required, "the consent checkbox is not required");
    assert.ok((checkbox?.labels?.length ?? 0) > 0, "the consent checkbox has no label");
    assert.ok((checkbox?.labels?.[0]?.textContent ?? "").includes(t.consentLabel), "the label is not the consent copy");

    // On load, only the preview was asked, with the token alone.
    assert.equal(app.browserCalls.length, 1, `the page made ${app.browserCalls.length} call(s) on load`);
    const preview = callsTo(app.browserCalls, "/api/v1/invitations/preview")[0];
    assert.equal(preview?.method, "POST");
    assert.deepEqual(preview?.body, { token: TOKEN }, "the preview body is not the token alone");

    // There is no field an address could be typed into: the consent box
    // is the page's only field before sign-in.
    assert.equal(body.querySelectorAll("input[type='email'], input[name='email'], input[autocomplete='email']").length, 0);
    assert.equal(body.querySelectorAll("input").length, 1, "the page has a field other than the consent box");

    // Nothing is sent until consent. Tried without it, the sign-in control
    // explains itself rather than sending.
    const send = buttonByText(body, t.sendCode);
    assert.ok(send, "no sign-in control on a valid invitation");
    await React.act(async () => {
      click(ui.dom, send as HTMLButtonElement);
    });
    await settle();
    assert.equal(app.browserCalls.length, 1, "a sign-in request was sent before consent");
    const explained = [...body.querySelectorAll("[role='alert']")].find((node) => (node.textContent ?? "").includes(t.consentRequired));
    assert.ok(explained, "no explanation when sign-in is tried without consent");
    assert.equal(checkbox?.getAttribute("aria-invalid"), "true", "the consent box does not say it is the problem");
    assert.ok(ui.dom.window.document.activeElement === checkbox, "focus did not move to the consent box");

    // With consent, the same control asks for the code.
    await React.act(async () => {
      click(ui.dom, checkbox as HTMLInputElement);
    });
    assert.notEqual(checkbox?.getAttribute("aria-invalid"), "true", "the consent box still says it is invalid after ticking");
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
    });
    await settle();
    assert.equal(callsTo(app.browserCalls, "/api/auth/invitation-code").length, 1, "consent did not unlock sign-in");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
  }
});

test("an expired invitation shows its own message with a contact hint and no sign-in control", async () => {
  const app = createApp({ backend: { preview: () => jsonResponse(200, aPreview("expired")) } });
  const ui = await openInvitation(app.fetch);
  try {
    const t = await copy();
    const body = ui.dom.window.document.body;
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.expiredTitle), "no expired title");
    assert.ok(text.includes(t.expiredBody), "no expired body");
    assert.ok(
      text.includes(t.contactHint.replace("{organisation}", ORGANISATION_NAME)),
      "no contact hint naming the organisation",
    );
    assert.equal(body.querySelectorAll("button, form, input, a[href]").length, 0, "an expired invitation still offers a control");
    assert.equal(text.includes(t.sendCode), false, "an expired invitation offers sign-in");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
  }
});

test("a revoked invitation shows its own message with a contact hint and no sign-in control", async () => {
  const app = createApp({ backend: { preview: () => jsonResponse(200, aPreview("revoked")) } });
  const ui = await openInvitation(app.fetch);
  try {
    const t = await copy();
    const body = ui.dom.window.document.body;
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.revokedTitle), "no revoked title");
    assert.ok(text.includes(t.revokedBody), "no revoked body");
    assert.ok(
      text.includes(t.contactHint.replace("{organisation}", ORGANISATION_NAME)),
      "no contact hint naming the organisation",
    );
    assert.equal(body.querySelectorAll("button, form, input, a[href]").length, 0, "a revoked invitation still offers a control");
    // Specific means specific: the two refusals are not each other's copy.
    assert.notEqual(t.expiredTitle, t.revokedTitle);
    assert.notEqual(t.expiredBody, t.revokedBody);
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
  }
});

test("a used invitation says it was already accepted and still offers sign-in", async () => {
  const app = createApp({ backend: { preview: () => jsonResponse(200, aPreview("used")) } });
  const ui = await openInvitation(app.fetch);
  try {
    const t = await copy();
    const body = ui.dom.window.document.body;
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.usedTitle), "no already-accepted title");
    assert.ok(text.includes(t.usedBody), "no already-accepted body");
    const send = buttonByText(body, t.sendCode);
    assert.ok(send, "a used invitation offers no sign-in");
    assert.equal(send?.disabled, false, "sign-in on a used invitation is disabled");
    // Consent was given at the first acceptance: the way back asks again
    // for the mailbox, not for the box.
    assert.equal(body.querySelectorAll("input[type='checkbox']").length, 0, "a used invitation asks for consent again");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
  }
});

test("an unknown link is its own state with a contact hint, and a malformed token asks nothing", async () => {
  const t = await copy();

  const unknown = createApp({ backend: { preview: () => backendError(404, "not_found", "No such invitation.") } });
  const first = await openInvitation(unknown.fetch);
  try {
    const body = first.dom.window.document.body;
    const text = pageText(first.dom.window.document);
    assert.ok(text.includes(t.notFoundTitle), "no not-found title");
    assert.ok(text.includes(t.notFoundBody), "no not-found body");
    assert.ok(text.includes(t.contactUnknownHint), "no contact hint on an unknown link");
    assert.equal(body.querySelectorAll("button, form, input").length, 0, "an unknown link offers a control");
  } finally {
    await first.unmount();
    first.restore();
    unknown.restore();
  }

  const malformed = createApp();
  const second = await openInvitation(malformed.fetch, { token: "not-a-token" });
  try {
    assert.ok(pageText(second.dom.window.document).includes(t.notFoundTitle), "a malformed token is not the not-found state");
    assert.equal(malformed.browserCalls.length, 0, "a malformed token was sent to the preview");
  } finally {
    await second.unmount();
    second.restore();
    malformed.restore();
  }
});

test("a browser that cannot reach the application is the offline state, and retry asks again", async () => {
  const t = await copy();
  let down = true;
  const app = createApp();
  const flaky = ((input: RequestInfo | URL, init?: RequestInit) =>
    down ? offlineFetch(input, init) : app.fetch(input, init)) as typeof globalThis.fetch;
  const ui = await openInvitation(flaky);
  try {
    const body = ui.dom.window.document.body;
    const text = pageText(ui.dom.window.document);
    assert.ok(text.includes(t.offlineTitle), "no offline title");
    assert.ok(text.includes(t.offlineBody), "no offline body");
    assert.ok(!text.includes(t.notFoundTitle), "a lost connection is called an invalid link");
    assert.equal(body.querySelectorAll("button, form, input").length, 1, "the offline state offers anything but retry");
    down = false;
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t.retry) as HTMLButtonElement);
    });
    await settle();
    assert.ok(pageText(ui.dom.window.document).includes(PROJECT_TITLE), "retry did not load the invitation");
    assert.equal(callsTo(app.browserCalls, "/api/v1/invitations/preview").length, 1, "retry did not ask the preview");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
  }
});

test("a backend that is unavailable, and one that is busy, are their own states with the waiting time", async () => {
  const t = await copy();

  // The backend's own 503, and a backend the bridge could not reach.
  for (const preview of [
    () => backendError(503, "service_unavailable", "down"),
    (): Response => { throw new Error("connection refused"); },
  ]) {
    const unavailable = createApp({ backend: { preview } });
    const first = await openInvitation(unavailable.fetch);
    try {
      const text = pageText(first.dom.window.document);
      assert.ok(text.includes(t.unavailableTitle), "no unavailable title");
      assert.ok(text.includes(t.unavailableBody), "no unavailable body");
      assert.equal(first.dom.window.document.body.querySelectorAll("form, input").length, 0);
    } finally {
      await first.unmount();
      first.restore();
      unavailable.restore();
    }
  }

  const busy = createApp({ backend: { preview: () => backendError(429, "too_many_requests", "busy", 37) } });
  const second = await openInvitation(busy.fetch);
  try {
    const text = pageText(second.dom.window.document);
    assert.ok(text.includes(t.rateLimitedTitle), "no rate-limit title");
    assert.ok(
      text.includes(t.rateLimitedBody.replace("{seconds}", "37")),
      "the rate-limit state does not show the waiting time",
    );
    assert.equal(second.dom.window.document.body.querySelectorAll("form, input").length, 0);
  } finally {
    await second.unmount();
    second.restore();
    busy.restore();
  }
});

test("while the preview is in flight the page is loading, with copy, and offers nothing", async () => {
  const t = await copy();
  const never = ((): Promise<Response> => new Promise<Response>(() => undefined)) as unknown as typeof globalThis.fetch;
  const ui = await openInvitation(never);
  try {
    const status = ui.dom.window.document.querySelector("[role='status']");
    assert.ok(status, "no loading region");
    assert.ok((status?.textContent ?? "").includes(t.loading), "the loading state has no copy of its own");
    assert.equal(ui.dom.window.document.body.querySelectorAll("button, form, input").length, 0, "the loading state offers a control");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("nothing the page sends names an address, and only the masked form is ever rendered", async () => {
  const t = await copy();
  const app = createApp();
  const ui = await openInvitation(app.fetch);
  try {
    const body = ui.dom.window.document.body;
    await React.act(async () => {
      click(ui.dom, body.querySelector("input[type='checkbox']") as HTMLInputElement);
    });
    await settle();
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t.sendCode) as HTMLButtonElement);
    });
    await settle();
    assert.ok(app.browserCalls.length > 1, "the sign-in request was never sent");
    for (const call of app.browserCalls) {
      const sent = JSON.stringify(call.body ?? {});
      assert.ok(!sent.includes(INVITED_EMAIL), `the page sent the address to ${call.path}`);
      assert.equal(
        Object.keys((call.body ?? {}) as Record<string, unknown>).includes("email"),
        false,
        `${call.path} was sent an email field`,
      );
    }
    const html = body.innerHTML;
    assert.ok(!html.includes(INVITED_EMAIL), "the whole address is in the page");
    assert.ok(html.includes(MASKED_EMAIL), "the masked address is not in the page");
  } finally {
    await ui.unmount();
    ui.restore();
    app.restore();
  }
});

test("the privacy notice on the page is the one under legal/, word for word and in order", async () => {
  const { readFileSync } = await import("node:fs");
  const { join } = await import("node:path");
  const file = readFileSync(join(import.meta.dirname, "..", "..", "legal", "privacy-notice-v1.md"), "utf8");
  const squash = (text: string): string => text.replace(/\s+/g, " ").trim();

  // The file, as headings, paragraphs and list items. What stands above
  // the first section is the file's own title and its note to the owner.
  type Section = { heading: string; blocks: Array<{ kind: "paragraph"; text: string } | { kind: "list"; items: string[] }> };
  const sections: Section[] = file.split(/^## /m).slice(1).map((part) => {
    const [heading = "", ...rest] = part.split("\n");
    const blocks = rest.join("\n").split(/\n\s*\n/).map((block) => block.trim()).filter((block) => block !== "");
    return {
      heading: squash(heading),
      blocks: blocks.map((block) =>
        block.startsWith("- ")
          ? { kind: "list" as const, items: block.slice(2).split(/\n- /).map(squash) }
          : { kind: "paragraph" as const, text: squash(block) }),
    };
  });
  assert.equal(sections.length, 5, "the notice under legal/ no longer has five sections");
  // Nothing in the file uses markup this reading would lose.
  assert.doesNotMatch(file.slice(file.indexOf("## ")), /^#{1,6} (?<!## )|[*_`[\]]|^\d+\. |^>/m, "the notice uses markup the page cannot show");

  const { getDictionary } = await import("../src/i18n");
  assert.deepEqual(getDictionary("en").privacyNotice.sections, sections, "the page's notice is not the notice under legal/");
});
