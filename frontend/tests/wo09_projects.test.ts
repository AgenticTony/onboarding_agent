// WO-09 AC-1 — the projects list: every project with status, client and
// created date; designed empty, loading and error states; the structure
// that carries it at 360 px and on desktop.
//
// Contract:
//   - every project of the organisation renders, newest first, with its
//     client's name (from the clients call), its status's label and its
//     created date
//   - the status-to-label mapping covers every status of the closed set
//   - an empty organisation, a still-loading screen and a failed load are
//     three distinct states with their own copy; the failed one offers a
//     retry that re-asks
//   - the table carries its column names inside every cell, the structure
//     the stacked 360 px layout is built on

import { test } from "node:test";
import assert from "node:assert/strict";
import * as React from "react";

import {
  renderUi,
  adminBackend,
  aClient,
  aProject,
  click,
  jsonResponse,
  recordedFetch,
} from "./wo09_helpers";
import { AdminProjectsScreen } from "../src/components/admin/projects-screen";
import {
  PROJECT_STATUSES,
  sortProjectsNewestFirst,
} from "../src/components/admin/derivers";
import { getDictionary } from "../src/i18n";

const t = () => getDictionary("en").admin;

test("every project renders, newest first, with client name, status label and created date", async () => {
  const older = aProject({
    id: "p0000000-0000-4000-8000-000000000001",
    title: "Warehouse reporting",
    created_at: "2026-12-01T10:00:00Z",
  });
  const newer = aProject({
    id: "p0000000-0000-4000-8000-000000000002",
    title: "Slot machine telemetry",
    created_at: "2026-12-10T10:00:00Z",
  });
  const backend = adminBackend({
    projects: [older, newer],
    clients: [aClient({ id: older.client_id, name: "Northwind Traders" })],
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const body = ui.dom.window.document.body;
    const rows = [...body.querySelectorAll("tbody tr")];
    assert.equal(rows.length, 2, "both projects render");
    const firstTitle = rows[0]?.querySelector("td")?.textContent ?? "";
    assert.match(firstTitle, /Slot machine telemetry/, "the newest project must be the first row");
    assert.match(body.textContent ?? "", /Northwind Traders/, "the client's name is shown, not its id");
    assert.match(body.textContent ?? "", /Draft/, "the status renders as its label");
    assert.ok(!/c1111111-1111-4111-8111-111111111111/.test(body.textContent ?? ""), "a client id leaked into the page");
    assert.match(body.textContent ?? "", /1 Dec 2026/, "the created date renders (in place of last activity)");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("the status-to-label mapping covers every status of the closed set", async () => {
  const projects = PROJECT_STATUSES.map((status, index) =>
    aProject({ id: `p0000000-0000-4000-8000-${String(index).padStart(12, "0")}`, title: `Project ${status}`, status }));
  const backend = adminBackend({ projects, clients: [aClient()] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const body = ui.dom.window.document.body.textContent ?? "";
    for (const status of PROJECT_STATUSES) {
      const label = t().status[status];
      assert.ok(label && label.length > 0, `no label for status ${status}`);
      assert.match(body, new RegExp(label), `status ${status} does not render its label`);
    }
    // The mapping is total: nothing falls through to the raw token.
    assert.equal(PROJECT_STATUSES.length, 8, "the closed set has eight statuses");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("an organisation with no projects shows the empty state, not a table", async () => {
  const backend = adminBackend({ projects: [], clients: [] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const body = ui.dom.window.document.body;
    assert.match(body.textContent ?? "", new RegExp(t().emptyProjects), "no empty-state copy");
    assert.equal(body.querySelectorAll("table").length, 0, "an empty table rendered");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a load still in flight shows the loading state with its own copy", async () => {
  // The first answer never arrives: the screen must be loading, forever.
  const never = recordedFetch(() => new Promise<Response>(() => undefined));
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: never.fetch }));
  try {
    const status = ui.dom.window.document.querySelector("[role='status']");
    assert.ok(status, "no loading region");
    assert.match(status?.textContent ?? "", new RegExp(t().loading), "the loading state has its own copy");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a failed load shows the error state, and retry re-asks and renders", async () => {
  let broken = true;
  const projects = [aProject()];
  const backend = recordedFetch((url: URL): Response => {
    if (url.pathname === "/api/v1/admin/projects") {
      if (broken) return jsonResponse(503, { error: { code: "service_unavailable", message: "down" }, request_id: "req-p-1" });
      return jsonResponse(200, projects);
    }
    if (url.pathname === "/api/v1/admin/clients") return jsonResponse(200, [aClient()]);
    if (url.pathname === "/api/v1/auth/me") return jsonResponse(200, { user_id: "u", kind: "org_member", role: "owner", organisation_id: "o", project_ids: [] });
    throw new Error(`unexpected call in test: ${url.pathname}`); // i18n-ok: developer-facing harness error, never rendered
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const body = ui.dom.window.document.body;
    assert.match(body.textContent ?? "", new RegExp(t().loadError), "no error-state copy");
    const retry = [...body.querySelectorAll("button")].find((b) => (b.textContent ?? "").trim() === t().retry);
    assert.ok(retry, "no retry control in the error state");
    broken = false;
    await React.act(async () => {
      click(ui.dom, retry as HTMLButtonElement);
    });
    assert.match(ui.dom.window.document.body.textContent ?? "", /Warehouse reporting/, "the retried load did not render");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("every cell carries its column name, the structure the 360 px stack is built on", async () => {
  const backend = adminBackend({ projects: [aProject()], clients: [aClient()] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const row = ui.dom.window.document.querySelector("tbody tr");
    assert.ok(row, "no project row");
    const cells = [...row.querySelectorAll("td")].map((cell) => cell.textContent ?? "");
    const copy = t();
    const expected = [copy.columnProject, copy.columnClient, copy.columnStatus, copy.columnCreated];
    for (const column of expected) {
      assert.ok(
        cells.some((content) => content.startsWith(column)),
        `no cell carries the column name "${column}"`,
      );
    }
    // Desktop keeps the header row; the stack hides it, not the names.
    const headers = [...ui.dom.window.document.querySelectorAll("thead th")].map((th) => th.textContent?.trim());
    for (const column of expected) {
      assert.ok(headers.includes(column), `no desktop header for "${column}"`);
    }
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("sorting is newest first, deterministically", () => {
  const a = aProject({ id: "p0000000-0000-4000-8000-00000000000a", created_at: "2026-12-01T10:00:00Z" });
  const b = aProject({ id: "p0000000-0000-4000-8000-00000000000b", created_at: "2026-12-10T10:00:00Z" });
  const c = aProject({ id: "p0000000-0000-4000-8000-00000000000c", created_at: "2026-12-10T10:00:00Z" });
  const sorted = sortProjectsNewestFirst([a, b, c]);
  assert.deepEqual(
    sorted.map((project) => project.id),
    ["p0000000-0000-4000-8000-00000000000b", "p0000000-0000-4000-8000-00000000000c", "p0000000-0000-4000-8000-00000000000a"],
    "newest first, id as the tiebreak",
  );
});
