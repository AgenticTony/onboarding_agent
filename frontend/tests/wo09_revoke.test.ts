// WO-09 AC-4 — the invitations table: each invitation with its derived
// status; revoke for an owner or admin, with a confirmation step; revoke
// disabled for invitations already terminal.
//
// Contract:
//   - the status is derived from the row the backend answers
//     (accepted_at, revoked_at, expires_at) and rendered as its label
//   - an owner or an admin sees the revoke control; an analyst does not
//     (the server would allow one — the control is the order's rule, a
//     server refusal still renders inline)
//   - revoke is disabled for accepted, revoked and expired rows
//   - revoking asks for confirmation, then posts exactly once; the row
//     shows the server's answer
//   - a server refusal renders inline, quoting the request id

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
  buttonsIncluding,
  isoIn,
  jsonResponse,
  recordedFetch,
  meResponse,
  afterDialogClose,
} from "./wo09_helpers";
import { AdminProjectsScreen } from "../src/components/admin/projects-screen";
import { invitationStatus } from "../src/components/admin/derivers";
import { getDictionary } from "../src/i18n";

const t = () => getDictionary("en").admin;
const apiCopy = () => getDictionary("en").apiErrors;

const PROJECT = aProject();

/** The four shapes the derivation must tell apart. */
function fourInvitations() {
  return [
    anInvitation({ id: "i0000000-0000-4000-8000-000000000001", email: "pending@northwind.test", expires_at: isoIn(7) }),
    anInvitation({ id: "i0000000-0000-4000-8000-000000000002", email: "accepted@northwind.test", accepted_at: "2026-12-12T09:00:00Z" }),
    anInvitation({ id: "i0000000-0000-4000-8000-000000000003", email: "revoked@northwind.test", revoked_at: "2026-12-11T09:00:00Z" }),
    anInvitation({ id: "i0000000-0000-4000-8000-000000000004", email: "expired@northwind.test", expires_at: isoIn(-2) }),
  ];
}

test("the derivation is the order's rule, in priority order", () => {
  const now = new Date();
  assert.equal(invitationStatus(anInvitation({ accepted_at: "2026-12-01T00:00:00Z", revoked_at: "2026-12-02T00:00:00Z", expires_at: isoIn(-1) })), "accepted", "accepted wins over everything");
  assert.equal(invitationStatus(anInvitation({ revoked_at: "2026-12-02T00:00:00Z", expires_at: isoIn(-1) })), "revoked", "revoked wins over expired");
  assert.equal(invitationStatus(anInvitation({ expires_at: isoIn(-1) })), "expired", "a past expiry is expired");
  assert.equal(invitationStatus(anInvitation({ expires_at: new Date(now.getTime() - 1000).toISOString() })), "expired", "the expiry boundary itself is expired");
  assert.equal(invitationStatus(anInvitation({ expires_at: isoIn(1) })), "pending", "a live invitation is pending");
});

test("the invitations table lists each invitation with its derived status", async () => {
  const backend = adminBackend({ projects: [PROJECT], clients: [aClient()], invitations: fourInvitations() });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
    });
    const body = ui.dom.window.document.body;
    for (const email of ["pending@northwind.test", "accepted@northwind.test", "revoked@northwind.test", "expired@northwind.test"]) {
      assert.match(body.textContent ?? "", new RegExp(email), `the row for ${email} did not render`);
    }
    const copy = t().invitationStatus;
    for (const label of [copy.pending, copy.accepted, copy.revoked, copy.expired]) {
      assert.match(body.textContent ?? "", new RegExp(label), `the status label "${label}" did not render`);
    }
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("an owner and an admin see the revoke control; an analyst does not", async () => {
  for (const role of ["owner", "admin", "analyst"]) {
    const backend = adminBackend({ role, projects: [PROJECT], clients: [aClient()], invitations: fourInvitations() });
    const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
    try {
      await React.act(async () => {
        click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
      });
      const revokeButtons = buttonsIncluding(ui.dom.window.document.body, t().revoke);
      if (role === "analyst") {
        assert.equal(revokeButtons.length, 0, `an analyst sees a revoke control (${revokeButtons.length})`);
      } else {
        assert.ok(revokeButtons.length >= 4, `a ${role} does not see the revoke controls`);
      }
    } finally {
      await ui.unmount();
      ui.restore();
    }
  }
});

test("revoke is unavailable for invitations that are already terminal, and clicking it does nothing", async () => {
  const backend = adminBackend({ projects: [PROJECT], clients: [aClient()], invitations: fourInvitations() });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
    });
    const body = ui.dom.window.document.body;
    // The invitations table is the one headed by the Email column.
    const invitationsTable = [...body.querySelectorAll("table")].find((table) =>
      (table.textContent ?? "").includes("pending@northwind.test"));
    assert.ok(invitationsTable, "no invitations table rendered");
    const rows = [...invitationsTable.querySelectorAll("tbody tr")] as HTMLTableRowElement[];
    assert.equal(rows.length, 4, "the four invitations did not render");
    const byEmail = new Map(rows.map((row) => [row.textContent ?? "", row]));
    const statuses: Array<[string, boolean]> = [
      ["pending@northwind.test", false],
      ["accepted@northwind.test", true],
      ["revoked@northwind.test", true],
      ["expired@northwind.test", true],
    ];
    for (const [email, unavailable] of statuses) {
      const row = [...byEmail.entries()].find(([text]) => text.includes(email))?.[1];
      assert.ok(row, `no row for ${email}`);
      const button = buttonsIncluding(row, t().revoke)[0];
      assert.ok(button, `no revoke control for ${email}`);
      // aria-disabled, never the disabled attribute: the control stays
      // focusable so the focus a successful revoke returns lands inside
      // the panel, not on the page body.
      assert.equal(button.getAttribute("aria-disabled") === "true", unavailable, `revoke for ${email} is ${unavailable ? "not marked unavailable" : "marked unavailable"}`);
      assert.equal(button.disabled, false, `revoke for ${email} must stay focusable`);
    }
    // Clicking an unavailable control opens nothing and posts nothing.
    const acceptedRow = [...byEmail.entries()].find(([text]) => text.includes("accepted@northwind.test"))?.[1] as HTMLTableRowElement;
    const acceptedButton = buttonsIncluding(acceptedRow, t().revoke)[0] as HTMLButtonElement;
    await React.act(async () => {
      click(ui.dom, acceptedButton);
    });
    assert.equal(ui.dom.window.document.querySelectorAll("[role='dialog']").length, 0, "an unavailable revoke opened a confirmation dialog");
    assert.equal(backend.calls.filter((call) => call.init.method === "POST").length, 0, "an unavailable revoke posted");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("revoking asks for confirmation, posts once, and renders the server's answer", async () => {
  let revokedAnswer: ReturnType<typeof anInvitation> | undefined;
  const pending = anInvitation({ id: "i0000000-0000-4000-8000-000000000001", email: "pending@northwind.test", expires_at: isoIn(7) });
  const backend = adminBackend({
    projects: [PROJECT],
    clients: [aClient()],
    invitations: [pending],
    onPost: (path) => {
      if (/\/revoke$/.test(path)) {
        revokedAnswer = { ...pending, revoked_at: "2026-12-15T12:00:00Z" };
        return jsonResponse(200, revokedAnswer);
      }
      return undefined;
    },
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
    });
    const body = ui.dom.window.document.body;
    const revoke = buttonsIncluding(body, t().revoke)[0] as HTMLButtonElement;
    await React.act(async () => {
      click(ui.dom, revoke);
    });
    // The confirmation step: a dialog that names what will happen, and no
    // request yet.
    const confirmDialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    assert.ok(confirmDialog, "no confirmation dialog");
    assert.match(confirmDialog.textContent ?? "", new RegExp(t().revokeTitle), "the confirmation does not say what it is doing");
    assert.equal(backend.calls.filter((call) => call.init.method === "POST").length, 0, "a revoke was posted without confirmation");

    const confirm = buttonByText(confirmDialog, t().revokeConfirm) as HTMLButtonElement;
    await React.act(async () => {
      click(ui.dom, confirm);
    });
    const posts = backend.calls.filter((call) => call.init.method === "POST" && /\/revoke$/.test(new URL(call.url).pathname));
    assert.equal(posts.length, 1, "the revoke was not posted exactly once");
    assert.equal(ui.dom.window.document.querySelectorAll("[role='dialog']").length, 0, "the confirmation dialog stayed open");
    assert.match(ui.dom.window.document.body.textContent ?? "", new RegExp(t().invitationStatus.revoked), "the row does not show the server's revoked answer");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a server refusal renders inline with the request id", async () => {
  const refusal = jsonResponse(409, { error: { code: "conflict", message: "accepted" }, request_id: "req-rv-1" }, { "X-Request-Id": "req-rv-1" });
  const backend = adminBackend({
    projects: [PROJECT],
    clients: [aClient()],
    invitations: [anInvitation({ id: "i0000000-0000-4000-8000-000000000001", email: "pending@northwind.test", expires_at: isoIn(7) })],
    onPost: (path) => (/\/revoke$/.test(path) ? refusal : undefined),
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
    });
    const revoke = buttonsIncluding(ui.dom.window.document.body, t().revoke)[0] as HTMLButtonElement;
    await React.act(async () => {
      click(ui.dom, revoke);
    });
    const confirmDialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    await React.act(async () => {
      click(ui.dom, buttonByText(confirmDialog, t().revokeConfirm) as HTMLButtonElement);
    });
    const expected = apiCopy().conflict.replace("{requestId}", "req-rv-1");
    assert.match(ui.dom.window.document.body.textContent ?? "", new RegExp(expected.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), "the refusal is not rendered inline with its request id");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("switching projects never shows another project's invitations, nor a stale answer", async () => {
  const A = aProject({ id: "p0000000-0000-4000-8000-00000000000a", title: "Project A" });
  const B = aProject({ id: "p0000000-0000-4000-8000-00000000000b", title: "Project B" });
  const lists: Record<string, ReturnType<typeof anInvitation>[]> = {
    [A.id]: [anInvitation({ id: "i0000000-0000-4000-8000-00000000000a", project_id: A.id, email: "a-only@northwind.test", expires_at: isoIn(7) })],
    [B.id]: [anInvitation({ id: "i0000000-0000-4000-8000-00000000000b", project_id: B.id, email: "b-only@northwind.test", expires_at: isoIn(7) })],
  };
  // A read for a held project answers only when the test says so. The
  // hold is one-shot: a project re-asked later is answered normally,
  // which is what a person switching back and forth meets.
  const held = new Set<string>();
  const resolvers: Record<string, (answer: Response) => void> = {};
  const backend = recordedFetch((url, init) => {
    const method = (init.method ?? "GET").toUpperCase();
    const path = url.pathname;
    if (method === "GET" && path === "/api/v1/auth/me") return jsonResponse(200, meResponse("owner"));
    if (method === "GET" && path === "/api/v1/admin/clients") return jsonResponse(200, [aClient()]);
    if (method === "GET" && path === "/api/v1/admin/projects") return jsonResponse(200, [A, B]);
    const match = path.match(/^\/api\/v1\/admin\/projects\/([^/]+)\/invitations$/);
    if (method === "GET" && match !== null) {
      const id = match[1] as string;
      if (held.delete(id)) return new Promise<Response>((resolve) => { resolvers[id] = resolve; });
      return jsonResponse(200, lists[id] ?? []);
    }
    throw new Error(`unexpected call in test: ${method} ${path}`); // i18n-ok: developer-facing harness error, never rendered
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  const invitationsButtonOf = (title: string): HTMLButtonElement => {
    const row = [...ui.dom.window.document.querySelectorAll("table tbody tr")].find((candidate) => (candidate.textContent ?? "").includes(title));
    const button = row === undefined ? undefined : buttonsIncluding(row, t().viewInvitations)[0];
    if (button === undefined) throw new Error(`no invitations button for "${title}"`); // i18n-ok: developer-facing harness error, never rendered
    return button;
  };
  const panelText = (): string => {
    const panel = ui.dom.window.document.querySelector("section[aria-labelledby='invitations-heading']");
    assert.ok(panel, "no invitations panel is open");
    return (panel.textContent ?? "").replace(/\s+/g, " ");
  };
  try {
    await React.act(async () => { click(ui.dom, invitationsButtonOf("Project A")); });
    assert.match(panelText(), /a-only@northwind\.test/, "project A's list did not load");

    // B's answer is held back: nothing of A may stay on screen.
    held.add(B.id);
    await React.act(async () => { click(ui.dom, invitationsButtonOf("Project B")); });
    const whileBLoads = panelText();
    await React.act(async () => { (resolvers[B.id] as (answer: Response) => void)(jsonResponse(200, lists[B.id])); });
    assert.doesNotMatch(whileBLoads, /a-only@northwind\.test/, "project B's panel showed project A's invitation while its own list loaded");
    assert.match(whileBLoads, new RegExp(t().invitationsLoading), "project B's panel showed no loading state");
    assert.match(panelText(), /b-only@northwind\.test/, "project B's list did not load");

    // A is asked first and answers last: its late answer must not land on B.
    held.add(A.id);
    await React.act(async () => { click(ui.dom, invitationsButtonOf("Project A")); });
    await React.act(async () => { click(ui.dom, invitationsButtonOf("Project B")); });
    assert.match(panelText(), /b-only@northwind\.test/, "project B's list did not load the second time");
    await React.act(async () => { (resolvers[A.id] as (answer: Response) => void)(jsonResponse(200, lists[A.id])); });
    assert.match(panelText(), /b-only@northwind\.test/, "project A's late answer replaced project B's list");
    assert.doesNotMatch(panelText(), /a-only@northwind\.test/, "project A's late answer put its invitation under project B");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("after a successful revoke, focus stays inside the invitations panel", async () => {
  const pending = anInvitation({ id: "i0000000-0000-4000-8000-000000000001", email: "pending@northwind.test", expires_at: isoIn(7) });
  const backend = adminBackend({
    projects: [PROJECT],
    clients: [aClient()],
    invitations: [pending],
    onPost: (path) => (/\/revoke$/.test(path) ? jsonResponse(200, { ...pending, revoked_at: "2026-12-15T12:00:00Z" }) : undefined),
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const body = ui.dom.window.document.body;
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t().viewInvitations) as HTMLButtonElement);
    });
    const revoke = buttonsIncluding(body, t().revoke)[0] as HTMLButtonElement;
    await React.act(async () => {
      click(ui.dom, revoke);
    });
    const confirmDialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    await React.act(async () => {
      click(ui.dom, buttonByText(confirmDialog, t().revokeConfirm) as HTMLButtonElement);
    });
    // Radix's close-time focus return runs one macrotask later.
    await afterDialogClose();
    assert.equal(ui.dom.window.document.querySelectorAll("[role='dialog']").length, 0, "the confirmation dialog did not close");
    const panel = ui.dom.window.document.querySelector("section[aria-labelledby='invitations-heading']");
    assert.ok(panel, "no invitations panel is open");
    assert.match(panel.textContent ?? "", new RegExp(t().invitationStatus.revoked), "the row does not show revoked");
    const active = ui.dom.window.document.activeElement;
    assert.notEqual(active, ui.dom.window.document.body, "focus was thrown to the page body: it was returned to a control that had just been made unavailable");
    assert.ok(panel.contains(active), "focus did not stay inside the invitations panel");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a failed invitations load shows the error state, and retry re-asks", async () => {
  let failFirstLoad = true;
  const backend = adminBackend({
    projects: [PROJECT],
    clients: [aClient()],
    invitations: [anInvitation({ email: "pending@northwind.test", expires_at: isoIn(7) })],
    onGet: (path) => (/\/invitations$/.test(path) && failFirstLoad ? jsonResponse(500, { error: { code: "internal", message: "boom" } }) : undefined),
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const body = ui.dom.window.document.body;
    await React.act(async () => {
      click(ui.dom, buttonByText(body, t().viewInvitations) as HTMLButtonElement);
    });
    assert.match(body.textContent ?? "", new RegExp(t().invitationsError), "a failed load shows no error copy");
    failFirstLoad = false;
    const retry = [...body.querySelectorAll("button")].find((b) => (b.textContent ?? "").trim() === t().retry);
    assert.ok(retry, "no retry control in the panel's error state");
    await React.act(async () => {
      click(ui.dom, retry as HTMLButtonElement);
    });
    assert.match(body.textContent ?? "", /pending@northwind\.test/, "the retried load did not render the list");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});
