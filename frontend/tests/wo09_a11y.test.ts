// WO-09 AC-5 — accessibility: every form control programmatically
// labelled, errors announced through aria-live, focus moving into a
// dialog on open and back to its trigger on close, and each screen's
// rendered markup passing axe-core with no serious or critical violation.
//
// axe-core's own documentation: `color-contrast` and `link-in-text-block`
// do not work under jsdom and are disabled (its Jest+React example
// disables exactly these two). Everything else runs.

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
  setInputValue,
  submitForm,
  axeSeriousAndCritical,
  afterDialogClose,
  isoIn,
} from "./wo09_helpers";
import { AdminProjectsScreen } from "../src/components/admin/projects-screen";
import { getDictionary } from "../src/i18n";

const t = () => getDictionary("en").admin;

/** Open the invitations panel for the one project. */
async function openInvitations(ui: Awaited<ReturnType<typeof renderUi>>): Promise<void> {
  await React.act(async () => {
    click(ui.dom, buttonByText(ui.dom.window.document.body, t().viewInvitations) as HTMLButtonElement);
  });
}

/** Open a dialog by its trigger text. */
async function openDialog(ui: Awaited<ReturnType<typeof renderUi>>, triggerText: string): Promise<HTMLElement> {
  await React.act(async () => {
    click(ui.dom, buttonByText(ui.dom.window.document.body, triggerText) as HTMLButtonElement);
  });
  const dialog = ui.dom.window.document.querySelector("[role='dialog']");
  if (dialog === null) throw new Error(`openDialog: "${triggerText}" did not open a dialog`); // i18n-ok: developer-facing harness error, never rendered
  return dialog as HTMLElement;
}

/** Every control in the document is labelled: a label element, an aria-label or an aria-labelledby. */
function unlabelledControls(dom: Document): string[] {
  const unlabelled: string[] = [];
  for (const control of dom.querySelectorAll("input, select, textarea, [role='combobox']")) {
    // `labels` is typed on the labelable elements, not on HTMLElement; the
    // selector only matches those (and the Select trigger, a button).
    const element = control as HTMLInputElement | HTMLButtonElement | HTMLSelectElement | HTMLTextAreaElement;
    // A control hidden from assistive technology (Radix Select's internal
    // native select, which only mirrors the value) owes no label.
    if (element.getAttribute("aria-hidden") === "true") continue;
    const name = element.getAttribute("name") ?? element.getAttribute("aria-label") ?? "";
    const labelledBy = element.getAttribute("aria-labelledby");
    const hasLabel = element.labels !== null && element.labels.length > 0;
    const hasLabelledBy = labelledBy !== null && labelledBy.split(/\s+/).every((id) => dom.getElementById(id) !== null);
    if (!hasLabel && !hasLabelledBy && element.getAttribute("aria-label") === null) {
      unlabelled.push(`${element.tagName.toLowerCase()}[${name}]`);
    }
  }
  // Every button names itself.
  for (const button of dom.querySelectorAll("button")) {
    const text = (button.textContent ?? "").trim();
    const aria = button.getAttribute("aria-label") ?? button.getAttribute("aria-labelledby");
    if (text === "" && aria === null) unlabelled.push("button[unnamed]");
  }
  return unlabelled;
}

test("every form control on every screen has a programmatically associated label", async () => {
  const backend = adminBackend({ projects: [aProject()], clients: [aClient()], invitations: [anInvitation()] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    assert.deepEqual(unlabelledControls(ui.dom.window.document), [], "unlabelled controls on the projects screen");

    const projectDialog = await openDialog(ui, t().newProject);
    assert.deepEqual(unlabelledControls(ui.dom.window.document), [], "unlabelled controls in the project form");
    await React.act(async () => { click(ui.dom, buttonByText(projectDialog, t().cancel) as HTMLButtonElement); });

    const clientDialog = await openDialog(ui, t().newClient);
    assert.deepEqual(unlabelledControls(ui.dom.window.document), [], "unlabelled controls in the client form");
    await React.act(async () => { click(ui.dom, buttonByText(clientDialog, t().cancel) as HTMLButtonElement); });

    await openInvitations(ui);
    assert.deepEqual(unlabelledControls(ui.dom.window.document), [], "unlabelled controls on the invitations screen");

    await openDialog(ui, t().invite);
    assert.deepEqual(unlabelledControls(ui.dom.window.document), [], "unlabelled controls in the invitation form");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("errors are announced through aria-live", async () => {
  const backend = adminBackend({ projects: [], clients: [] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    const clientDialog = await openDialog(ui, t().newClient);
    await React.act(async () => {
      submitForm(ui.dom, clientDialog.querySelector("form") as HTMLFormElement);
    });
    const error = [...clientDialog.querySelectorAll("p")].find((p) => (p.textContent ?? "").includes(t().nameRequired));
    assert.ok(error, "no rendered error for the empty name");
    assert.ok(
      error?.getAttribute("aria-live") !== null || error?.getAttribute("role") === "alert",
      "a validation error is not announced",
    );
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("focus moves into the dialog on open and back to its trigger on close", async () => {
  const backend = adminBackend({ projects: [aProject()], clients: [aClient()], invitations: [anInvitation()] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await openInvitations(ui);
    const trigger = buttonByText(ui.dom.window.document.body, t().invite) as HTMLButtonElement;
    await React.act(async () => {
      click(ui.dom, trigger);
    });
    const dialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    const active = ui.dom.window.document.activeElement;
    assert.ok(dialog.contains(active), `focus did not move into the dialog (it is on ${active?.tagName})`);

    await React.act(async () => {
      dialog.dispatchEvent(new ui.dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    await afterDialogClose();
    // Identity compared through `ok`, never `equal`: two DOM elements that
    // fail an `equal` are myers-diffed by node:assert, and diffing two
    // cyclic jsdom element graphs never finishes — the runner hangs instead
    // of failing (the WO-09 finding).
    assert.ok(
      ui.dom.window.document.activeElement === trigger,
      "focus did not return to the dialog's trigger after Escape",
    );

    // The revoke confirmation moves focus the same way.
    const revoke = buttonsIncluding(ui.dom.window.document.body, t().revoke)[0] as HTMLButtonElement;
    await React.act(async () => {
      click(ui.dom, revoke);
    });
    const confirmDialog = ui.dom.window.document.querySelector("[role='dialog']") as HTMLElement;
    assert.ok(confirmDialog.contains(ui.dom.window.document.activeElement), "focus did not move into the confirmation dialog");
    await React.act(async () => {
      click(ui.dom, buttonByText(confirmDialog, t().cancel) as HTMLButtonElement);
    });
    await afterDialogClose();
    assert.ok(
      ui.dom.window.document.activeElement === revoke,
      "focus did not return to the revoke trigger after the dialog closed",
    );
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("the projects screen passes axe-core with no serious or critical violation", async () => {
  const backend = adminBackend({
    projects: [aProject({ status: "in_progress" }), aProject({ id: "p0000000-0000-4000-8000-000000000009", title: "Second project", status: "archived", created_at: "2026-12-02T10:00:00Z" })],
    clients: [aClient()],
    invitations: [],
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    assert.deepEqual(await axeSeriousAndCritical(ui.dom), [], "serious or critical axe violations on the projects screen");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("the create dialogs, open, pass axe-core with no serious or critical violation", async () => {
  const backend = adminBackend({ projects: [], clients: [aClient()] });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await openDialog(ui, t().newProject);
    assert.deepEqual(await axeSeriousAndCritical(ui.dom), [], "serious or critical axe violations in the project dialog");
    await React.act(async () => {
      click(ui.dom, buttonByText(ui.dom.window.document, t().cancel) as HTMLButtonElement);
    });
    await openDialog(ui, t().newClient);
    assert.deepEqual(await axeSeriousAndCritical(ui.dom), [], "serious or critical axe violations in the client dialog");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});

test("the invitations screen and the invite dialog, with its created link, pass axe-core", async () => {
  const backend = adminBackend({
    projects: [aProject()],
    clients: [aClient()],
    invitations: [
      anInvitation({ id: "i0000000-0000-4000-8000-000000000001", email: "pending@northwind.test", expires_at: isoIn(7) }),
      anInvitation({ id: "i0000000-0000-4000-8000-000000000002", email: "accepted@northwind.test", accepted_at: "2026-12-12T09:00:00Z" }),
    ],
    createdInvitation: { ...anInvitation({ email: "buyer@northwind.test" }), invitation_url: "https://app.test/invite/tOkEnSeCrEt0000000000000000000000000" },
  });
  const ui = await renderUi(React.createElement(AdminProjectsScreen, { fetchImpl: backend.fetch }));
  try {
    await openInvitations(ui);
    assert.deepEqual(await axeSeriousAndCritical(ui.dom), [], "serious or critical axe violations on the invitations screen");

    const dialog = await openDialog(ui, t().invite);
    await React.act(async () => {
      setInputValue(ui.dom, dialog.querySelector("input[name='email']") as HTMLInputElement, "buyer@northwind.test");
    });
    await React.act(async () => {
      submitForm(ui.dom, dialog.querySelector("form") as HTMLFormElement);
    });
    assert.deepEqual(await axeSeriousAndCritical(ui.dom), [], "serious or critical axe violations in the invite dialog with its link");
  } finally {
    await ui.unmount();
    ui.restore();
  }
});
