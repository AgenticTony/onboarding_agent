/**
 * Shared fakes and the jsdom harness for the WO-09 contract tests.
 *
 * Not a test file: `tests/run.ts` only globs `*.test.ts`, and each
 * criterion's check runs one test file alone, so nothing here may carry
 * state another file must set up first.
 *
 * The harness is the WO-08 jsdom dance extended for Radix: the unified
 * `radix-ui` package reads constructors (`MutationObserver`,
 * `HTMLFormElement`, …) from `globalThis`, and Node ships its own
 * `Event`/`CustomEvent` that jsdom's `dispatchEvent` refuses — so every
 * name is overridden from the fresh jsdom window, unconditionally, and
 * restored afterwards. `scrollIntoView` and the pointer-capture methods
 * do not exist in jsdom at all and are stubbed on the prototypes.
 */

import * as React from "react";
import { act } from "react";
import { JSDOM } from "jsdom";
import { createRequire } from "node:module";

import { recordedFetch, jsonResponse } from "./wo08_helpers";

export { recordedFetch, jsonResponse };

/** Constructors and helpers Radix resolves from `globalThis`. */
const PASSTHROUGH = [
  "MutationObserver", "HTMLFormElement", "HTMLElement", "HTMLInputElement",
  "HTMLTextAreaElement", "HTMLButtonElement", "Element", "Node", "NodeList",
  "NodeFilter", "Document", "DocumentFragment", "ShadowRoot", "CustomEvent",
  "Event", "KeyboardEvent", "MouseEvent", "PointerEvent", "FocusEvent",
  "DOMException", "getComputedStyle", "requestAnimationFrame",
  "cancelAnimationFrame", "matchMedia", "scrollTo",
] as const;

/** One installed jsdom document, restored by `restore()`. */
export interface UiDom {
  dom: JSDOM;
  restore: () => void;
}

/**
 * Install a fresh jsdom document as the process globals.
 *
 * @param url - The page URL the document pretends to be at.
 * @returns The jsdom handle and the restore function, in a `finally`.
 */
export function installUiDom(url = "https://app.test/admin"): UiDom {
  const dom = new JSDOM(
    "<!doctype html><html lang='en'><head><title>Admin</title></head><body><div id='root'></div></body></html>",
    { url },
  );
  const navigatorDescriptor = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const previousReactEnv = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  const saved: Array<[string, PropertyDescriptor | undefined]> = [];
  const overrides: Array<[string, unknown]> = [
    ["document", dom.window.document],
    ["window", dom.window],
    ["navigator", dom.window.navigator],
  ];
  for (const name of PASSTHROUGH) {
    const value = (dom.window as unknown as Record<string, unknown>)[name];
    if (value !== undefined) overrides.push([name, value]);
  }
  for (const [name, value] of overrides) {
    saved.push([name, Object.getOwnPropertyDescriptor(globalThis, name)]);
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  }
  // jsdom omissions Radix leans on.
  const elementPrototype = (dom.window as unknown as { Element: { prototype: Record<string, unknown> } }).Element.prototype;
  const htmlPrototype = (dom.window as unknown as { HTMLElement: { prototype: Record<string, unknown> } }).HTMLElement.prototype;
  const restoreScroll = htmlPrototype.scrollIntoView;
  const restoreHasCapture = elementPrototype.hasPointerCapture;
  const restoreSetCapture = elementPrototype.setPointerCapture;
  const restoreReleaseCapture = elementPrototype.releasePointerCapture;
  htmlPrototype.scrollIntoView = () => undefined;
  elementPrototype.hasPointerCapture = () => false;
  elementPrototype.setPointerCapture = () => undefined;
  elementPrototype.releasePointerCapture = () => undefined;
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  return {
    dom,
    restore: () => {
      htmlPrototype.scrollIntoView = restoreScroll;
      elementPrototype.hasPointerCapture = restoreHasCapture;
      elementPrototype.setPointerCapture = restoreSetCapture;
      elementPrototype.releasePointerCapture = restoreReleaseCapture;
      for (const [name, descriptor] of saved.reverse()) {
        if (descriptor) Object.defineProperty(globalThis, name, descriptor);
        else delete (globalThis as Record<string, unknown>)[name];
      }
      if (navigatorDescriptor) Object.defineProperty(globalThis, "navigator", navigatorDescriptor);
      else delete (globalThis as { navigator?: unknown }).navigator;
      (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = previousReactEnv;
    },
  };
}

/** One rendered React tree in its own jsdom document. */
export interface Ui {
  dom: JSDOM;
  container: HTMLElement;
  root: { render: (node: React.ReactNode) => void; unmount: () => void };
  rerender: (element: React.ReactElement) => Promise<void>;
  unmount: () => Promise<void>;
  restore: () => void;
}

/**
 * Render one element into a fresh jsdom document.
 *
 * `react-dom/client` is imported after the globals are in place — it
 * probes the document once, at import time, to decide how input events
 * work (the WO-08 finding).
 *
 * @param element - The element to render.
 * @param url - The page URL the document pretends to be at.
 * @returns The rendering handle; call `restore()` in `finally`.
 */
export async function renderUi(element: React.ReactElement, url = "https://app.test/admin"): Promise<Ui> {
  const ui = installUiDom(url);
  const ReactDOMClient = await import("react-dom/client");
  const container = ui.dom.window.document.getElementById("root");
  if (container === null) throw new Error("renderUi: no #root in the harness document"); // i18n-ok: developer-facing harness error, never rendered
  const root = ReactDOMClient.createRoot(container);
  await act(async () => {
    root.render(element);
  });
  return {
    dom: ui.dom,
    container,
    root,
    rerender: async (next) => {
      await act(async () => {
        root.render(next);
      });
    },
    unmount: async () => {
      await act(async () => {
        root.unmount();
      });
    },
    restore: ui.restore,
  };
}

/**
 * Set a controlled input's value the way React tracks it.
 *
 * React tracks values through the native setter, so assigning `.value`
 * directly looks like no change at all (the WO-08 finding).
 */
export function setInputValue(dom: JSDOM, input: HTMLInputElement, value: string): void {
  const nativeSetter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set;
  if (nativeSetter === undefined) throw new Error("setInputValue: no native value setter"); // i18n-ok: developer-facing harness error, never rendered
  nativeSetter.call(input, value);
  input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
}

/** Submit a form through its own submit event. */
export function submitForm(dom: JSDOM, form: HTMLFormElement): void {
  form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
}

/** Click an element through a bubbling, cancelable mouse event. */
export function click(dom: JSDOM, element: Element): void {
  element.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));
}

/** Press one key on an element through a bubbling, cancelable keydown. */
export function pressKey(dom: JSDOM, element: Element, key: string): void {
  element.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
}

/** Find a button (or `[role=button]`) by its exact text content. */
export function buttonByText(root: ParentNode, text: string): HTMLButtonElement | null {
  const buttons = [...root.querySelectorAll("button")];
  return (buttons.find((b) => (b.textContent ?? "").trim() === text) as HTMLButtonElement | undefined) ?? null;
}

/** Every button whose text contains the substring. */
export function buttonsIncluding(root: ParentNode, text: string): HTMLButtonElement[] {
  return [...root.querySelectorAll("button")].filter((b) => (b.textContent ?? "").includes(text));
}

/**
 * Open a Radix Select by keyboard and choose the item whose text contains
 * `optionText`.
 *
 * The keyboard path is the one jsdom can drive honestly: no pointer
 * events, no pointer capture.
 */
export async function chooseSelectOption(ui: Ui, trigger: HTMLElement, optionText: string): Promise<void> {
  await act(async () => {
    trigger.focus();
    trigger.dispatchEvent(new ui.dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true }));
  });
  const options = [...ui.dom.window.document.querySelectorAll("[role='option']")] as HTMLElement[];
  const target = options.find((option) => (option.textContent ?? "").includes(optionText));
  if (target === undefined) {
    const shown = options.map((option) => option.textContent ?? "").join(" | ");
    throw new Error(`chooseSelectOption: no option containing "${optionText}" (options: ${shown})`); // i18n-ok: developer-facing harness error, never rendered
  }
  await act(async () => {
    target.dispatchEvent(new ui.dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
  });
}

/** How many times a string occurs in the page: text nodes and input values. */
export function occurrencesInPage(dom: JSDOM, needle: string): number {
  let count = 0;
  let index = (dom.window.document.body.textContent ?? "").indexOf(needle);
  while (index !== -1) {
    count += 1;
    index = (dom.window.document.body.textContent ?? "").indexOf(needle, index + needle.length);
  }
  for (const input of dom.window.document.querySelectorAll("input, textarea")) {
    if ((input as HTMLInputElement).value.includes(needle)) count += 1;
  }
  return count;
}

/**
 * Yield to the event loop after a dialog closes.
 *
 * Radix's close-time focus return (its `onCloseAutoFocus`) runs inside a
 * `setTimeout(…, 0)` in react-focus-scope's unmount cleanup: the dialog's
 * DOM is removed synchronously, jsdom silently resets `activeElement` to
 * the body, and focus is restored to the trigger one macrotask later —
 * exactly as a browser does it. `act` drains React's work, not Radix's
 * foreign timer, so an assertion made straight after the close races that
 * timer. Awaiting one timer of our own is ordered after Radix's (FIFO),
 * so the focus the user would see has landed by the time we look.
 */
export async function afterDialogClose(): Promise<void> {
  await new Promise<void>((resolve) => setTimeout(resolve, 0));
}

/** Run axe-core against the harness document, serious and critical only.
 *
 * axe-core binds `window` and `document` in its module closure at load
 * time (its whole bundle is `(function axeFunction(window){ … })
 * (typeof window === 'object' ? window : this)`), so one instance can
 * only ever scan the jsdom window that was global when it loaded, and it
 * validates the run context with `instanceof window.Node` against that
 * one window. This harness installs a fresh window per render, so every
 * scan re-evaluates the CommonJS bundle by dropping its module-cache
 * entry first (a query string on an ES-module import does NOT bypass
 * the cache — verified by probe); the fresh closure captures the window
 * this scan's document lives in.
 */
export async function axeSeriousAndCritical(dom: JSDOM): Promise<string[]> {
  const nodeRequire = createRequire(import.meta.url);
  const axePath = nodeRequire.resolve("axe-core");
  delete nodeRequire.cache[axePath];
  const axe = nodeRequire(axePath) as typeof import("axe-core");
  const results = await axe.run(dom.window.document.documentElement, {
    rules: {
      // axe-core's own jsdom guidance: these two rules do not work there.
      "color-contrast": { enabled: false },
      "link-in-text-block": { enabled: false },
    },
  });
  return results.violations
    .filter((violation) => violation.impact === "serious" || violation.impact === "critical")
    .map((violation) => `${violation.impact} ${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join("; ")}`);
}

// Bootstrap document — installed at this module's import, never restored.
//
// Radix captures `globalThis.document` while its modules load
// (`react-use-layout-effect` picks the real hook or a noop in one
// module-level ternary), and a Portal whose layout effect never runs
// renders nothing at all. So a document must exist on globalThis before
// ANY module that imports `radix-ui` executes — which means before this
// file's importer (a test file) proceeds to its own component imports.
// Nothing ever renders into this bootstrap document; every `renderUi`
// installs and restores its own. Test files must keep importing this
// helper before their components (every WO-09 test file does).
void installUiDom("https://app.test/bootstrap");

/** One invented client row, as the backend answers it. */
export function aClient(overrides: Partial<{ id: string; name: string; contact_email: string | null; created_at: string }> = {}): {
  id: string;
  name: string;
  contact_email: string | null;
  created_at: string;
} {
  return {
    id: overrides.id ?? "c1111111-1111-4111-8111-111111111111",
    name: overrides.name ?? "Northwind Traders",
    contact_email: overrides.contact_email ?? "contact@northwind.test",
    created_at: overrides.created_at ?? "2026-11-01T09:00:00Z",
  };
}

/** One invented project row, as the backend answers it. */
export function aProject(overrides: Partial<{
  id: string;
  client_id: string;
  title: string;
  description: string | null;
  status: string;
  created_at: string;
}> = {}): {
  id: string;
  client_id: string;
  title: string;
  description: string | null;
  status: string;
  created_at: string;
} {
  return {
    id: overrides.id ?? "p2222222-2222-4222-8222-222222222222",
    client_id: overrides.client_id ?? "c1111111-1111-4111-8111-111111111111",
    title: overrides.title ?? "Warehouse reporting",
    description: overrides.description ?? null,
    status: overrides.status ?? "draft",
    created_at: overrides.created_at ?? "2026-12-01T10:00:00Z",
  };
}

/** One invented invitation row, as the backend answers it (never a token). */
export function anInvitation(overrides: Partial<{
  id: string;
  project_id: string;
  email: string;
  role: string;
  expires_at: string;
  created_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
}> = {}): {
  id: string;
  project_id: string;
  email: string;
  role: string;
  expires_at: string;
  created_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
} {
  return {
    id: overrides.id ?? "i3333333-3333-4333-8333-333333333333",
    project_id: overrides.project_id ?? "p2222222-2222-4222-8222-222222222222",
    email: overrides.email ?? "buyer@northwind.test",
    role: overrides.role ?? "client",
    expires_at: overrides.expires_at ?? isoIn(14, 0),
    created_at: overrides.created_at ?? "2026-12-10T08:00:00Z",
    accepted_at: overrides.accepted_at ?? null,
    revoked_at: overrides.revoked_at ?? null,
  };
}

/** An ISO timestamp `days` (and `hours`) from now. */
export function isoIn(days: number, hours = 0): string {
  return new Date(Date.now() + days * 86_400_000 + hours * 3_600_000).toISOString();
}

/** The caller's own identity, as `/v1/auth/me` answers it. */
export function meResponse(role = "owner"): {
  user_id: string;
  kind: string;
  role: string;
  organisation_id: string;
  project_ids: string[];
} {
  return {
    user_id: "11111111-1111-4111-8111-111111111111",
    kind: "org_member",
    role,
    organisation_id: "o4444444-4444-4444-8444-444444444444",
    project_ids: [],
  };
}

/**
 * A recorded backend that answers the admin surface from tables.
 *
 * POST answers are per-test: `onPost(path)` returns the response for one
 * state-changing call, or `undefined` to answer 201 with a canned row.
 */
export function adminBackend(setup: {
  role?: string;
  clients?: ReturnType<typeof aClient>[];
  projects?: ReturnType<typeof aProject>[];
  invitations?: ReturnType<typeof anInvitation>[];
  createdClient?: ReturnType<typeof aClient>;
  createdProject?: ReturnType<typeof aProject>;
  createdInvitation?: (ReturnType<typeof anInvitation> & { invitation_url: string }) | undefined;
  onGet?: (path: string) => Response | undefined;
  onPost?: (path: string, body: unknown) => Response | undefined;
}) {
  return recordedFetch((url: URL, init: RequestInit): Response => {
    const method = (init.method ?? "GET").toUpperCase();
    const path = url.pathname;
    if (method === "GET") {
      const answered = setup.onGet?.(path);
      if (answered !== undefined) return answered;
    }
    if (method === "GET" && path === "/api/v1/auth/me") return jsonResponse(200, meResponse(setup.role));
    if (method === "GET" && path === "/api/v1/admin/clients") return jsonResponse(200, setup.clients ?? []);
    if (method === "GET" && path === "/api/v1/admin/projects") return jsonResponse(200, setup.projects ?? []);
    if (method === "GET" && /^\/api\/v1\/admin\/projects\/[^/]+\/invitations$/.test(path)) {
      return jsonResponse(200, setup.invitations ?? []);
    }
    if (method === "POST") {
      const answer = setup.onPost?.(path, init.body === undefined ? undefined : JSON.parse(String(init.body)));
      if (answer !== undefined) return answer;
      if (path === "/api/v1/admin/clients") return jsonResponse(201, setup.createdClient ?? aClient());
      if (path === "/api/v1/admin/projects") return jsonResponse(201, setup.createdProject ?? aProject());
      if (/^\/api\/v1\/admin\/projects\/[^/]+\/invitations$/.test(path)) {
        return jsonResponse(201, setup.createdInvitation ?? { ...anInvitation(), invitation_url: "https://app.test/invite/tok-fixed-000000000000000000000000000" });
      }
    }
    throw new Error(`unexpected call in test: ${method} ${path}`); // i18n-ok: developer-facing harness error, never rendered
  });
}
