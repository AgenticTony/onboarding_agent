// WO-09 AC-3 — the invitation dialog: an email, a role and an expiry; one
// API call; the link exactly once in a copyable field with the once-only
// warning; closing the dialog clears the link from component state.
//
// Contract:
//   - the dialog presents the email field, the role (fixed: client — the
//     backend's closed model refuses a role in the body) and the expiry
//   - an invalid email shows copy and posts nothing
//   - one POST, whose body carries email and expiry_in_days and no role
//   - the invitation_url appears exactly once in the page, inside a
//     copyable field, beside the warning that it will not be shown again
//   - the link is in no storage and no URL; closing the dialog removes
//     it; a fresh mount (a reload) shows nothing of it
//   - a 409 renders inline, quoting the request id

import { test } from "node:test";
import assert from "node:assert/strict";
import * as React from "react";

import {
  renderUi,
  adminBackend,
  aClient,
  aProject,
  anInvitation,
  click,
  buttonByText,
  setInputValue,
  submitForm,
  chooseSelectOption,
  occurrencesInPage,
  jsonResponse,
  recordedFetch,
  meResponse,
  isoIn,
} from "./wo09_helpers";
import { AdminProjectsScreen } from "../src/components/admin/projects-screen";
import { InvitationCreateSchema } from "../src/components/admin/schemas";
import { getDictionary, interpolate } from "../src/i18n";

const t = () => getDictionary("en").admin;
const apiCopy = () => getDictionary("en").apiErrors;
/** The label of one expiry option, as the dialog builds it. */
const expiryChoice = (days: number): string => interpolate(t().expiryDays, { days });

const LINK = "https://app.test/invite/tOkEnSeCrEt0000000000000000000000000";
const INVITE_BUTTON = () => t().invite;

/** Open the invitations panel for the one project and the invite dialog. */
async function openInviteDialog(ui: Awaited<ReturnType<typeof renderUi>>): Promise<HTMLElement> {
  await React.act(async () => {
    click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
  });
  await React.act(async () => {
    click(ui.dom, buttonByText(ui.dom.window.document.body, INVITE_BUTTON()) as HTMLButtonElement);
  });
  const dialog = ui.dom.window.document.querySelector("[role='dialog']");
  if (dialog === null) throw new Error("openInviteDialog: the dialog did not open"); // i18n-ok: developer-facing harness error, never rendered
  return dialog as HTMLElement;
}

test("the invitation schema (shared with the form) refuses what the backend refuses", () => {
  assert.equal(InvitationCreateSchema.safeParse({ email: "", expiry_in_days: 14 }).success, false, "an empty email is refused");
  assert.equal(InvitationCreateSchema.safeParse({ email: "nope", expiry_in_days: 14 }).success, false, "a malformed email is refused");
  assert.equal(InvitationCreateSchema.safeParse({ email: "buyer@northwind.test", expiry_in_days: 0 }).success, false, "a zero-day expiry is refused");
  assert.equal(InvitationCreateSchema.safeParse({ email: "buyer@northwind.test", expiry_in_days: 91 }).success, false, "a 91-day expiry is refused");
  assert.equal(InvitationCreateSchema.safeParse({ email: "buyer@northwind.test", expiry_in_days: 30 }).success, true, "a valid invitation is accepted");
});

test("the dialog takes an email, a fixed role and an expiry", async () => {
  const backend = adminBackend({ projects: [aProject()], clients: [aClient()], invitations: [anInvitation()] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    const email = dialog.querySelector("input[name='email']") as HTMLInputElement;
    assert.ok(email, "no email field");
    assert.ok(email.labels !== null && email.labels.length > 0, "the email field has no associated label");
    assert.match(dialog.textContent ?? "", new RegExp(t().inviteRoleLabel), "the role is not presented");
    assert.match(dialog.textContent ?? "", new RegExp(t().inviteRoleValue), "the fixed role value is not presented");
    const trigger = dialog.querySelector("[role='combobox']") as HTMLButtonElement;
    assert.ok(trigger, "no expiry control");
    assert.match(trigger.textContent ?? "", /14/, "the expiry control does not show its days");
    assert.ok(trigger.labels !== null && trigger.labels.length > 0, "the expiry control has no associated label");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("an invalid email shows copy and posts nothing", async () => {
  const backend = adminBackend({ projects: [aProject()], clients: [aClient()], invitations: [] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    assert.match(dialog.textContent ?? "", new RegExp(t().emailRequired), "no copy for a missing email");
    const input = dialog.querySelector("input[name='email']") as HTMLInputElement;
    await React.act(async () => {
      setInputValue(ui.dom, input, "not-an-email");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    assert.match(dialog.textContent ?? "", new RegExp(t().inviteEmailInvalid), "no copy for a malformed email");
    assert.equal(backend.calls.filter((call) => call.init.method === "POST").length, 0, "a request was made for an invalid invitation");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("one POST whose body carries email and expiry — and no role, which the backend forbids", async () => {
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    invitations: [],
    createdInvitation: { ...anInvitation({ email: "buyer@northwind.test" }), invitation_url: LINK },
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    const trigger = dialog.querySelector("[role='combobox']") as HTMLElement;
    await chooseSelectOption(ui, trigger, expiryChoice(30));
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    const posts = backend.calls.filter((call) => call.init.method === "POST" && /\/invitations$/.test(new URL(call.url).pathname));
    assert.equal(posts.length, 1, "the invitation was not posted exactly once");
    assert.deepEqual(JSON.parse(String(posts[0]?.init.body)), { email: "buyer@northwind.test", expiry_in_days: 30 });
    assert.ok(!("role" in (JSON.parse(String(posts[0]?.init.body)) as object)), "a role was sent — the backend's closed model refuses one");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("the link appears exactly once, copyable, beside the once-only warning; in no storage and no URL", async () => {
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    invitations: [],
    createdInvitation: { ...anInvitation({ email: "buyer@northwind.test" }), invitation_url: LINK },
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    assert.match(dialog.textContent ?? "", new RegExp(t().linkWarning), "the once-only warning is not shown");
    const field = ui.dom.window.document.querySelector("input[readonly]") as HTMLInputElement | null;
    assert.ok(field, "the link is not in a readonly, copyable field");
    assert.equal(field?.value, LINK, "the copyable field does not hold the link");
    assert.equal(occurrencesInPage(ui.dom, LINK), 1, "the link is not in the page exactly once");
    assert.ok(buttonByText(ui.dom.window.document.body, t().copyLink), "no copy control for the link");

    const storages: Array<Storage> = [ui.dom.window.localStorage, ui.dom.window.sessionStorage];
    for (const storage of storages) {
      for (let index = 0; index < storage.length; index += 1) {
        const key = storage.key(index) ?? "";
        const value = storage.getItem(key) ?? "";
        assert.ok(!value.includes(LINK) && !key.includes(LINK), `the link reached ${storage === storages[0] ? "local" : "session"} storage`);
      }
    }
    assert.ok(!ui.dom.window.location.href.includes(LINK), "the link reached the address bar");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("closing the dialog removes the link from the page; reopening shows none of it", async () => {
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    invitations: [],
    createdInvitation: { ...anInvitation({ email: "buyer@northwind.test" }), invitation_url: LINK },
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    let dialog = await openInviteDialog(ui);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    assert.equal(occurrencesInPage(ui.dom, LINK), 1, "the link did not render");

    const close = [...dialog.querySelectorAll("button")].find((b) => (b.textContent ?? "").trim() === t().close);
    assert.ok(close, "no close control in the dialog");
    await React.act(async () => {
      click(ui.dom, close as HTMLButtonElement);
    });
    assert.equal(occurrencesInPage(ui.dom, LINK), 0, "closing the dialog did not remove the link");
    assert.equal(ui.dom.window.document.querySelectorAll("[role='dialog']").length, 0, "the dialog did not close");

    // Reopening starts clean: fresh form, no link.
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, INVITE_BUTTON()) as HTMLButtonElement);
    });
    dialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    assert.equal(occurrencesInPage(ui.dom, LINK), 0, "a reopened dialog still shows the link");
    const email = dialog.querySelector("input[name='email']") as HTMLInputElement;
    assert.equal(email.value, "", "a reopened dialog kept the old email");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a reload (a fresh mount) shows nothing of the link", async () => {
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    invitations: [anInvitation({ email: "buyer@northwind.test" })],
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
    });
    // The list endpoint never carries the URL; a fresh mount renders it.
    assert.equal(occurrencesInPage(ui.dom, LINK), 0, "the link survived a reload");
    assert.match(ui.dom.window.document.body.textContent ?? "", /buyer@northwind\.test/, "the invitation row itself did not render");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a 409 renders inline with the request id, and no link is shown", async () => {
  const conflict = jsonResponse(409, { error: { code: "conflict", message: "pending" }, request_id: "req-inv-1" }, { "X-Request-Id": "req-inv-1" });
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    invitations: [],
    onPost: (path) => (/\/invitations$/.test(path) ? conflict : undefined),
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    const expected = apiCopy().conflict.replace("{requestId}", "req-inv-1");
    assert.match(dialog.textContent ?? "", new RegExp(expected.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), "the 409 is not rendered inline with its request id");
    assert.equal(occurrencesInPage(ui.dom, LINK), 0, "a link was shown for a failed creation");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

/**
 * Where a string is held in React memory: every function component's
 * props and state hooks, searched for `needle` (review round 1: the page
 * shows nothing of the link once the dialog closes, so only the fiber
 * tree can see a token the panel kept).
 */
function heldInComponentState(ui: Awaited<ReturnType<typeof renderUi>>, needle: string): string[] {
  const containerKey = Object.keys(ui.container).find((key) => key.startsWith("__reactContainer$"));
  if (containerKey === undefined) return ["no React container on #root"];
  const seen = new WeakSet<object>();
  const search = (value: unknown, path: string, depth: number): string | null => {
    if (value === null || value === undefined || depth > 6) return null;
    if (typeof value === "string") return value.includes(needle) ? path : null;
    if (typeof value !== "object" || value instanceof ui.dom.window.Node) return null;
    if (seen.has(value as object)) return null;
    seen.add(value as object);
    if (Array.isArray(value)) {
      for (let index = 0; index < value.length; index += 1) {
        const hit = search(value[index], `${path}[${index}]`, depth + 1);
        if (hit !== null) return hit;
      }
      return null;
    }
    for (const key of Object.keys(value as Record<string, unknown>)) {
      if (key.startsWith("__react") || ["return", "child", "sibling", "alternate", "stateNode", "_owner"].includes(key)) continue;
      const hit = search((value as Record<string, unknown>)[key], `${path}.${key}`, depth + 1);
      if (hit !== null) return hit;
    }
    return null;
  };
  const found: string[] = [];
  const walk = (fiber: { type: unknown; memoizedProps: unknown; memoizedState: unknown; child: unknown; sibling: unknown } | null): void => {
    if (fiber === null) return;
    if (typeof fiber.type === "function") {
      const name = (fiber.type as { displayName?: string; name?: string }).displayName ?? (fiber.type as { name?: string }).name ?? "anonymous";
      const inProps = search(fiber.memoizedProps, `${name}.props`, 0);
      if (inProps !== null) found.push(inProps);
      let hook = fiber.memoizedState as { memoizedState?: unknown; next?: unknown } | null;
      let index = 0;
      while (hook !== null && typeof hook === "object" && "memoizedState" in hook && index < 40) {
        const inState = search(hook.memoizedState, `${name}.state[${index}]`, 0);
        if (inState !== null) found.push(inState);
        hook = hook.next as typeof hook;
        index += 1;
      }
    }
    walk(fiber.child as typeof fiber);
    walk(fiber.sibling as typeof fiber);
  };
  walk((ui.container as unknown as Record<string, unknown>)[containerKey] as Parameters<typeof walk>[0]);
  return found;
}

test("closing the dialog leaves the link in no component's state", async () => {
  // The list re-read that follows a creation FAILS here, so the row the
  // panel prepended is the one that survives in its state: if that row
  // still carried the creation response, its token would outlive the
  // dialog for as long as the page is open.
  let created = false;
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    createdInvitation: { ...anInvitation(), invitation_url: LINK },
    onPost: (path) => {
      if (/\/invitations$/.test(path)) created = true;
      return undefined;
    },
    onGet: (path) => (created && /\/invitations$/.test(path)
      ? jsonResponse(500, { error: { code: "internal", message: "boom" } })
      : undefined),
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().close) as HTMLButtonElement);
    });
    assert.equal(ui.dom.window.document.querySelectorAll("[role='dialog']").length, 0, "the dialog did not close");
    assert.equal((ui.dom.window.document.body.textContent ?? "").includes(LINK), false, "the link is still in the page");
    // The panel keeps rows, never creation responses: a token stored in
    // panel state would outlive the dialog for as long as the page is open.
    assert.deepEqual(heldInComponentState(ui, LINK), [], "after the dialog closed the link is still held in component state");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("sending an invitation again shows the superseded row as revoked", async () => {
  // What the real route does: earlier pending invitations for the same
  // address are revoked in the same transaction as the new one.
  const first = anInvitation({ id: "i0000000-0000-4000-8000-000000000001", email: "buyer@northwind.test", expires_at: isoIn(14) });
  let rows = [first];
  let sequence = 2;
  const backend = recordedFetch((url, init) => {
    const method = (init.method ?? "GET").toUpperCase();
    const path = url.pathname;
    if (method === "GET" && path === "/api/v1/auth/me") return jsonResponse(200, meResponse("owner"));
    if (method === "GET" && path === "/api/v1/admin/clients") return jsonResponse(200, [aClient()]);
    if (method === "GET" && path === "/api/v1/admin/projects") return jsonResponse(200, [aProject()]);
    if (method === "GET" && /\/invitations$/.test(path)) return jsonResponse(200, rows);
    if (method === "POST" && /\/invitations$/.test(path)) {
      const body = JSON.parse(String(init.body)) as { email: string };
      rows = rows.map((row) => (row.email === body.email && row.revoked_at === null && row.accepted_at === null
        ? { ...row, revoked_at: new Date().toISOString() }
        : row));
      const created = anInvitation({ id: `i0000000-0000-4000-8000-00000000000${sequence}`, email: body.email, expires_at: isoIn(14) });
      sequence += 1;
      rows = [created, ...rows];
      return jsonResponse(201, { ...created, invitation_url: LINK });
    }
    throw new Error(`unexpected call in test: ${method} ${path}`); // i18n-ok: developer-facing harness error, never rendered
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().close) as HTMLButtonElement);
    });
    const panel = ui.dom.window.document.querySelector("section[aria-labelledby='invitations-heading']");
    assert.ok(panel, "no invitations panel is open");
    const rowTexts = [...panel.querySelectorAll("tbody tr")].map((row) => (row.textContent ?? "").replace(/\s+/g, " "));
    assert.equal(rowTexts.length, 2, "expected two rows for the address");
    assert.equal(rowTexts.filter((row) => row.includes(t().invitationStatus.pending)).length, 1,
      `an invitation the server revoked is still shown as pending: ${rowTexts.join(" | ")}`);
    assert.equal(rowTexts.filter((row) => row.includes(t().invitationStatus.revoked)).length, 1,
      `the superseded invitation is not shown as revoked: ${rowTexts.join(" | ")}`);
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a clipboard that does not exist says so instead of claiming the link was copied", async () => {
  // jsdom ships no navigator.clipboard, which is exactly the refusal this
  // tests: the button must not claim "Copied" when nothing was written.
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    createdInvitation: { ...anInvitation(), invitation_url: LINK },
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const dialog = await openInviteDialog(ui);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().copyLink) as HTMLButtonElement);
    });
    assert.match(ui.dom.window.document.body.textContent ?? "", new RegExp(t().copyFailed), "a refused copy shows no failure copy");
    assert.doesNotMatch(ui.dom.window.document.body.textContent ?? "", new RegExp(`\\b${t().copied}\\b`), "the button claims the link was copied");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});
