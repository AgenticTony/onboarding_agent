// WO-09 AC-2 — creating a client and a project: validated forms whose
// schemas are shared with these tests, server errors rendered inline, a
// duplicate client name surfaced, and the new project at the top of the
// list.
//
// Contract:
//   - the form and the test import the same Zod schema, so the test
//     cannot drift from what the user meets
//   - an invalid submit shows copy and sends nothing
//   - a duplicate client name is surfaced against the loaded clients, and
//     a server that accepts it anyway is rendered (the server's word is
//     final)
//   - a valid project creation posts the exact body the backend's closed
//     model defines, and the new project appears at the top of the list
//   - a 409 and a 422 render inline, where the user is looking, quoting
//     the request id

import { test } from "node:test";
import assert from "node:assert/strict";
import * as React from "react";

import {
  renderUi,
  adminBackend,
  aClient,
  aProject,
  click,
  buttonByText,
  setInputValue,
  submitForm,
  chooseSelectOption,
  jsonResponse,
} from "./wo09_helpers";
import { AdminProjectsScreen } from "../src/components/admin/projects-screen";
import {
  ClientCreateSchema,
  ProjectCreateSchema,
} from "../src/components/admin/schemas";
import { getDictionary } from "../src/i18n";

const t = () => getDictionary("en").admin;
const apiCopy = () => getDictionary("en").apiErrors;

test("the client schema (shared with the form) accepts and refuses what the backend does", () => {
  assert.equal(ClientCreateSchema.safeParse({ name: "" }).success, false, "an empty name is refused");
  assert.equal(ClientCreateSchema.safeParse({ name: " ".repeat(5) }).success, false, "a blank name is refused after trimming");
  assert.equal(ClientCreateSchema.safeParse({ name: "a".repeat(121) }).success, false, "a 121-character name is refused");
  assert.equal(
    ClientCreateSchema.safeParse({ name: "Northwind Traders", contact_email: "not-an-email" }).success,
    false,
    "a malformed email is refused",
  );
  const ok = ClientCreateSchema.safeParse({ name: "  Northwind Traders  ", contact_email: "" });
  assert.equal(ok.success, true, "a valid client with no email is accepted");
  if (ok.success) assert.equal(ok.data.name, "Northwind Traders", "the name is trimmed");
});

test("the project schema (shared with the form) accepts and refuses what the backend does", () => {
  assert.equal(ProjectCreateSchema.safeParse({ client_id: "", title: "T" }).success, false, "a missing client is refused");
  assert.equal(ProjectCreateSchema.safeParse({ client_id: "c1", title: "" }).success, false, "an empty title is refused");
  assert.equal(ProjectCreateSchema.safeParse({ client_id: "c1", title: "a".repeat(201) }).success, false, "a 201-character title is refused");
  assert.equal(
    ProjectCreateSchema.safeParse({ client_id: "c1", title: "T", description: "a".repeat(20_001) }).success,
    false,
    "a 20 001-character description is refused",
  );
  assert.equal(ProjectCreateSchema.safeParse({ client_id: "c1", title: "T", description: "" }).success, true, "an empty description is accepted");
});

test("the client form: an invalid submit shows copy and sends nothing", async () => {
  const backend = adminBackend({ projects: [], clients: [] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().newClient) as HTMLButtonElement);
    });
    const form = ui.dom.window.document.querySelector("[role='dialog'] form");
    assert.ok(form, "the client form did not open");
    await React.act(async () => {
      submitForm(ui.dom, form as HTMLFormElement);
    });
    assert.match(ui.dom.window.document.querySelector("[role='dialog']")?.textContent ?? "", new RegExp(t().nameRequired), "no copy for a missing name");
    const posts = backend.calls.filter((call) => call.init.method === "POST");
    assert.equal(posts.length, 0, "a request was made for an invalid form");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a duplicate client name is surfaced, and a server that accepts it is rendered", async () => {
  const created = aClient({ id: "c9999999-9999-4999-8999-999999999999", name: "NORTHWIND traders", created_at: "2026-12-15T12:00:00Z" });
  const backend = adminBackend({
    projects: [],
    clients: [aClient({ name: "Northwind Traders" })],
    createdClient: created,
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().newClient) as HTMLButtonElement);
    });
    const dialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    const input = dialog.querySelector("input[name='name']") as HTMLInputElement;
    await React.act(async () => {
      setInputValue(ui.dom, input, "northwind traders");
    });
    assert.match(dialog.textContent ?? "", new RegExp(t().duplicateName), "a duplicate name is not surfaced");
    // The server is the final word: the submit still posts.
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    const posts = backend.calls.filter((call) => call.init.method === "POST" && call.url.endsWith("/api/v1/admin/clients"));
    assert.equal(posts.length, 1, "a duplicate name was not posted");
    assert.deepEqual(JSON.parse(String(posts[0]?.init.body)), { name: "northwind traders", contact_email: null });
    // The server accepted it: the client is rendered — open the project
    // form and the new client is one of its options.
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().newProject) as HTMLButtonElement);
    });
    const projectDialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    const trigger = projectDialog.querySelector("[role='combobox']") as HTMLElement;
    assert.ok(trigger, "no client select in the project form");
    await React.act(async () => {
      trigger.focus();
      trigger.dispatchEvent(new ui.dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true }));
    });
    const options = [...ui.dom.window.document.querySelectorAll("[role='option']")].map((option) => option.textContent ?? "");
    assert.ok(
      options.some((text) => text.includes("NORTHWIND traders")),
      "the server-accepted client is not offered to the project form",
    );
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("the project form: validation, then creation with the new project on top", async () => {
  const existing = aProject({ id: "p0000000-0000-4000-8000-000000000001", title: "Warehouse reporting", created_at: "2026-12-01T10:00:00Z" });
  const created = aProject({
    id: "p0000000-0000-4000-8000-0000000000ff",
    title: "Slot machine telemetry",
    created_at: "2026-12-15T12:00:00Z",
    client_id: "c1111111-1111-4111-8111-111111111111",
  });
  const backend = adminBackend({ projects: [existing], clients: [aClient()], createdProject: created });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().newProject) as HTMLButtonElement);
    });
    const dialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    const form = dialog.querySelector("form") as HTMLFormElement;
    await React.act(async () => {
      submitForm(ui.dom, form);
    });
    assert.match(dialog.textContent ?? "", new RegExp(t().clientRequired), "no copy for a missing client");
    assert.match(dialog.textContent ?? "", new RegExp(t().titleRequired), "no copy for a missing title");
    assert.equal(backend.calls.filter((call) => call.init.method === "POST").length, 0, "a request was made for an invalid project form");

    const trigger = dialog.querySelector("[role='combobox']") as HTMLElement;
    await chooseSelectOption(ui, trigger, "Northwind Traders");
    const title = dialog.querySelector("input[name='title']") as HTMLInputElement;
    await React.act(async () => {
      setInputValue(ui.dom, title, "Slot machine telemetry");
    });
    await React.act(async () => {
      submitForm(ui.dom, form);
    });
    const posts = backend.calls.filter((call) => call.init.method === "POST" && call.url.endsWith("/api/v1/admin/projects"));
    assert.equal(posts.length, 1, "the project was not posted");
    assert.deepEqual(
      JSON.parse(String(posts[0]?.init.body)),
      { client_id: "c1111111-1111-4111-8111-111111111111", title: "Slot machine telemetry", description: null },
    );
    const firstRow = ui.dom.window.document.querySelector("tbody tr td");
    assert.match(firstRow?.textContent ?? "", /Slot machine telemetry/, "the new project is not at the top of the list");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("a 409 and a 422 from the server render inline, quoting the request id", async () => {
  const conflict = jsonResponse(409, { error: { code: "conflict", message: "server says no" }, request_id: "req-409" }, { "X-Request-Id": "req-409" });
  const invalid = jsonResponse(422, { error: { code: "validation_error", message: "server says no" }, request_id: "req-422" }, { "X-Request-Id": "req-422" });
  const backend = adminBackend({
    projects: [],
    clients: [aClient()],
    createdClient: aClient(),
    onPost: (path) => (path.endsWith("/clients") ? conflict : path.endsWith("/projects") ? invalid : undefined),
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().newClient) as HTMLButtonElement);
    });
    let dialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='name']") as HTMLInputElement, "Contoso");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    const expected409 = apiCopy().conflict.replace("{requestId}", "req-409");
    assert.match(dialog.textContent ?? "", new RegExp(expected409.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), "the 409 is not rendered inline with its request id");
    // Close the failed dialog, as a user would, before the next case.
    await React.act(async () => {
      click(ui.dom, buttonByText(dialog, t().cancel) as HTMLButtonElement);
    });

    // A 422 on the project creation renders the same way, where the user is.
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document.body, t().newProject) as HTMLButtonElement);
    });
    dialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    const trigger = dialog.querySelector("[role='combobox']") as HTMLElement;
    await chooseSelectOption(ui, trigger, "Northwind Traders");
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='title']") as HTMLInputElement, "T");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    dialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    const expected422 = apiCopy().validation.replace("{requestId}", "req-422");
    assert.match(dialog.textContent ?? "", new RegExp(expected422.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")), "the 422 is not rendered inline with its request id");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});
