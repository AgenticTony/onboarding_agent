// WO-10 AC-4 — the onboarding landing: what a client sees after
// acceptance, before anything is recorded or sent.
//
// Contract:
//   - a welcome message, a plain-language explanation of the discovery
//     process, an estimated duration, the progress summary, the privacy
//     and recording statement and a visible text option
//   - the estimate is one pure function of the number of uncovered
//     essential slots; the slot count is pinned to the framework the
//     backend actually serves, so it cannot drift from it
//   - the progress summary is the starting state: nothing covered yet
//   - nothing is recorded or streamed before the client acts
//   - the landing is the page at `/p/{projectId}`; `/p` resolves to the
//     client's one project; a project the visitor cannot see is not found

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
  callsTo,
  backendError,
  jsonResponse,
  renderUi,
  click,
  buttonByText,
  APP_ORIGIN,
  PROJECT_ID,
} from "./wo10_helpers";

const BACKEND_ROOT = join(import.meta.dirname, "..", "..", "backend");
const SRC = join(import.meta.dirname, "..", "src");

type Estimate = typeof import("../src/components/client/estimate");
type Landing = typeof import("../src/components/client/onboarding-landing");
type LandingCopy = ReturnType<typeof import("../src/i18n").getDictionary>["landing"];

/** The estimate, loaded inside each test (red first). */
async function estimate(): Promise<Estimate> {
  return load<typeof import("../src/components/client/estimate")>("../src/components/client/estimate", "WO-10 AC-4: the duration estimate");
}

/** The landing component, loaded inside each test (red first). */
async function landing(): Promise<Landing> {
  return load<typeof import("../src/components/client/onboarding-landing")>("../src/components/client/onboarding-landing", "WO-10 AC-4: the onboarding landing");
}

/** The landing copy, read inside the test (the dictionary is data). */
async function copy(): Promise<LandingCopy> {
  const dictionary = (await import("../src/i18n")).getDictionary("en");
  assert.ok(dictionary.landing, "WO-10: the landing has no dictionary file yet (src/i18n/en/landing.ts, composed by the index)");
  return dictionary.landing;
}

/** A static render of the landing, as text. */
async function renderLanding(): Promise<{ html: string; text: string }> {
  const { OnboardingLanding } = await landing();
  const html = ReactDOMServer.renderToStaticMarkup(React.createElement(OnboardingLanding, { projectTitle: "Warehouse reporting" }));
  return { html, text: html.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/&quot;/g, '"').replace(/\s+/g, " ") };
}

/** The greatest common divisor. */
function gcd(a: number, b: number): number {
  return b === 0 ? a : gcd(b, a % b);
}

test("the estimate is one pure function of the uncovered essential slots, and its boundaries hold", async () => {
  const { estimateMinutes, MINUTES_PER_SLOT, ESTIMATE_GRANULARITY_MINUTES, FRAMEWORK_V1_ESSENTIAL_SLOTS } = await estimate();

  // Minutes per slot is copy: a named constant, whole and positive.
  assert.ok(Number.isInteger(MINUTES_PER_SLOT) && MINUTES_PER_SLOT > 0, "minutes per slot is not a positive whole number");
  assert.ok(Number.isInteger(ESTIMATE_GRANULARITY_MINUTES) && ESTIMATE_GRANULARITY_MINUTES > 0, "the granularity is not a positive whole number");

  // Nothing uncovered takes no time: zero is zero, not a granularity step.
  assert.equal(estimateMinutes(0), 0);

  // One open slot is rounded up to the granularity.
  assert.equal(estimateMinutes(1), ESTIMATE_GRANULARITY_MINUTES);

  // The smallest count whose time lands exactly on the granularity is
  // not rounded further; one below it is rounded up to the same figure.
  const exact = ESTIMATE_GRANULARITY_MINUTES / gcd(MINUTES_PER_SLOT, ESTIMATE_GRANULARITY_MINUTES);
  assert.equal(estimateMinutes(exact), exact * MINUTES_PER_SLOT, "a count that needs no rounding was rounded");
  assert.equal(estimateMinutes(exact - 1), exact * MINUTES_PER_SLOT, "a count just below an exact fit was not rounded up to it");

  // The starting state: every essential slot open.
  const raw = FRAMEWORK_V1_ESSENTIAL_SLOTS * MINUTES_PER_SLOT;
  const rounded = Math.ceil(raw / ESTIMATE_GRANULARITY_MINUTES) * ESTIMATE_GRANULARITY_MINUTES;
  assert.equal(estimateMinutes(FRAMEWORK_V1_ESSENTIAL_SLOTS), rounded);
  assert.ok(rounded >= raw && rounded - raw < ESTIMATE_GRANULARITY_MINUTES, "the estimate rounds down or overshoots");

  // Monotonic: covering a slot never adds time; zero is reached.
  let previous = Number.POSITIVE_INFINITY;
  for (let slots = FRAMEWORK_V1_ESSENTIAL_SLOTS; slots >= 0; slots -= 1) {
    const minutes = estimateMinutes(slots);
    assert.ok(minutes <= previous, `covering a slot added time at ${slots}`);
    assert.ok(Number.isInteger(minutes), `the estimate at ${slots} is not a whole number of minutes`);
    previous = minutes;
  }
  assert.equal(previous, 0);

  // Deterministic.
  assert.equal(estimateMinutes(7), estimateMinutes(7));

  // A count that is not a count is refused, never estimated.
  for (const absurd of [-1, -0.5, 1.5, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
    assert.throws(() => estimateMinutes(absurd), RangeError, `${absurd} was estimated`);
  }
});

test("the slot counts are pinned to the framework the backend serves", async () => {
  const { FRAMEWORK_V1_ESSENTIAL_SLOTS, FRAMEWORK_V1_SLOTS, FRAMEWORK_V1_AREAS } = await estimate();
  const source = readFileSync(join(BACKEND_ROOT, "app", "discovery", "framework", "v1.py"), "utf8");
  const start = source.indexOf("FRAMEWORK_V1 = Framework(");
  assert.ok(start >= 0, "framework v1 no longer releases FRAMEWORK_V1");
  const released = source.slice(start);

  // One triple per slot: `(slot_id, essential, requirement_kind)`. Three
  // of the 45 wrap onto a second line, so both totals are asserted: a
  // pattern that missed a wrapped triple shows as a wrong total.
  const triples = [...released.matchAll(/\(\s*"([a-z_]+)"\s*,\s*(True|False)\s*,/g)];
  assert.equal(triples.length, 45, "the framework's slot triples were miscounted");
  assert.equal(triples.filter((match) => match[2] === "True").length, 33, "the framework's essential slots were miscounted");
  assert.equal([...released.matchAll(/_area\(\s*"/g)].length, 10, "the framework's areas were miscounted");

  assert.equal(FRAMEWORK_V1_SLOTS, 45, "the landing's slot count drifted from the framework");
  assert.equal(FRAMEWORK_V1_ESSENTIAL_SLOTS, 33, "the landing's essential count drifted from the framework");
  assert.equal(FRAMEWORK_V1_AREAS, 10, "the landing's area count drifted from the framework");
});

test("the landing shows the welcome, the explanation, the estimate, the starting progress, the privacy statement and a text option", async () => {
  const { estimateMinutes, formatDuration, FRAMEWORK_V1_ESSENTIAL_SLOTS } = await estimate();
  const t = await copy();
  const { html, text } = await renderLanding();

  // The welcome names the project.
  assert.ok(text.includes("Warehouse reporting"), "the landing does not name the project");
  assert.ok(text.includes(t.welcomeTitle), "no welcome message");

  // The discovery process, explained in plain language, step by step.
  assert.ok(t.explanationSteps.length >= 3, "the discovery process is not explained");
  for (const step of t.explanationSteps) assert.ok(text.includes(step), "an explanation step is not shown");

  // The estimate is derived from the count of essential slots, and is
  // presented as an estimate.
  const duration = formatDuration(estimateMinutes(FRAMEWORK_V1_ESSENTIAL_SLOTS));
  assert.ok(text.includes(duration), `the estimate "${duration}" is not shown`);
  assert.ok(text.includes(t.durationLabel), "the estimate is not labelled as one");
  assert.match(t.durationTemplate, /\{duration\}/, "the duration template takes no duration");
  assert.match(t.durationTemplate, /\b(estimat|about|roughly)\b/i, "the duration is not presented as an estimate");
  assert.ok(text.includes(t.durationTemplate.replace("{duration}", duration)), "the estimate is not shown in its template");

  // The progress summary is the starting state: nothing covered.
  assert.ok(html.includes('role="progressbar"'), "no progress bar");
  assert.ok(html.includes('aria-valuemax="33"'), "the progress bar's maximum is not the essential slot count");
  assert.ok(html.includes('aria-valuenow="0"'), "the starting progress is not zero");
  assert.ok(html.includes('aria-valuemin="0"'));
  const summary = t.progressNothingCovered.replace("{covered}", "0").replace("{total}", String(FRAMEWORK_V1_ESSENTIAL_SLOTS));
  assert.ok(text.includes(summary), "the summary does not say that nothing is covered yet");
  assert.ok(text.includes(t.progressLabel), "no progress summary label");

  // The privacy and recording statement, in full.
  assert.ok(text.includes(t.recordingTitle), "no privacy and recording heading");
  assert.ok(t.recordingStatement.length >= 2, "the statement is too thin to cover privacy and recording");
  for (const line of t.recordingStatement) assert.ok(text.includes(line), "part of the privacy and recording statement is missing");

  // A visible text option: a real control, not a picture of one.
  assert.ok(text.includes(t.textOption), "no text option");
  assert.ok(html.includes("<button"), "the text option is not a control");
});

test("nothing is recorded or streamed before the client acts", async () => {
  const { OnboardingLanding } = await landing();
  const t = await copy();
  const restoreConsole = quietConsole();
  const app = createApp();
  try {
    // A client who has just been accepted: a session in the jar, and the
    // one read the landing makes of the project.
    await plantVerifiedSession(app.store);
    const { fetchLandingProject } = await load<typeof import("../src/lib/api/landing")>("../src/lib/api/landing", "WO-10 AC-4: the landing's project read");
    const project = await fetchLandingProject(app.store.adapter, { projectId: PROJECT_ID, fetch: app.upstream });
    assert.deepEqual(project, { ok: true, project: { id: PROJECT_ID, title: "Warehouse reporting", status: "in_progress" } });
    const reads = app.upstreamCalls.filter((call) => call.path.startsWith("/api/"));
    assert.deepEqual(reads.map((call) => `${call.method} ${call.path}`), [`GET /api/v1/projects/${PROJECT_ID}`]);

    // The landing itself issues nothing — on render, or when the client
    // acts on the text option before there is an interview to open.
    const ui = await renderUi(React.createElement(OnboardingLanding, { projectTitle: "Warehouse reporting" }), `${APP_ORIGIN}/p/${PROJECT_ID}`);
    try {
      const option = buttonByText(ui.dom.window.document.body, t.textOption);
      assert.ok(option, "no text option to press");
      await React.act(async () => {
        click(ui.dom, option);
      });
      assert.deepEqual(
        app.upstreamCalls.filter((call) => call.path.startsWith("/api/")).map((call) => `${call.method} ${call.path}`),
        [`GET /api/v1/projects/${PROJECT_ID}`],
        "the landing made a call of its own",
      );
      assert.equal(
        app.upstreamCalls.some((call) => (call.headers.get("accept") ?? "").includes("text/event-stream")),
        false,
        "the landing subscribes to a stream",
      );
    } finally {
      await ui.unmount();
      ui.restore();
    }
  } finally {
    app.restore();
    restoreConsole();
  }
});

test("the landing is the page at /p/{projectId}, and /p resolves to the client's one project", async () => {
  const { fetchOwnProjectPath, fetchLandingProject } = await load<typeof import("../src/lib/api/landing")>("../src/lib/api/landing", "WO-10 AC-4: the landing's project reads");
  const restoreConsole = quietConsole();
  const opened: ReturnType<typeof createApp>[] = [];
  const open = async (backend?: NonNullable<Parameters<typeof createApp>[0]>["backend"]): Promise<ReturnType<typeof createApp>> => {
    const app = createApp({ backend });
    opened.push(app);
    await plantVerifiedSession(app.store);
    return app;
  };
  try {
    // The route files exist and compose the landing the way the order says.
    const projectPage = readFileSync(join(SRC, "app", "p", "[projectId]", "page.tsx"), "utf8");
    assert.match(projectPage, /OnboardingLanding/, "/p/[projectId] does not render the landing");
    assert.match(projectPage, /fetchLandingProject/, "/p/[projectId] does not read the project it was asked for");
    assert.match(projectPage, /notFound/, "/p/[projectId] shows the landing for a project the visitor cannot see");
    // An outage and an ended session are their own answers on both pages.
    for (const [name, page] of [["/p/[projectId]", projectPage], ["/p", readFileSync(join(SRC, "app", "p", "page.tsx"), "utf8")]] as const) {
      assert.match(page, /"unreachable"\)[\s\S]{0,40}return <ServiceUnreachable \/>/, `${name} calls an outage "not found"`);
      assert.match(page, /"no-session"\)[\s\S]{0,240}redirect\(CLIENT_SIGN_IN_PATH\)/, `${name} calls an ended session "not found"`);
    }
    const entryPage = readFileSync(join(SRC, "app", "p", "page.tsx"), "utf8");
    assert.match(entryPage, /fetchOwnProjectPath/, "/p does not resolve the client's project");
    assert.match(entryPage, /redirect\(/, "/p does not redirect to the project");
    const layout = readFileSync(join(SRC, "app", "p", "layout.tsx"), "utf8");
    assert.match(layout, /CLIENT_SIGN_IN_PATH/, "the client shell no longer sends a visitor without a session to the invitation entry");

    // Exactly one project: the way in, asked for with the session.
    const one = await open();
    assert.deepEqual(await fetchOwnProjectPath(one.store.adapter, { fetch: one.upstream }), { ok: true, path: `/p/${PROJECT_ID}` });
    assert.deepEqual(callsTo(one.backendCalls, "/api/v1/projects").map((call) => call.method), ["GET"]);
    assert.equal(one.backendCalls[0]?.headers.get("authorization")?.startsWith("Bearer "), true, "the project list was asked for without the session");

    // No project, or several, is not a project to land on: never a guess.
    const none = await open({ projects: () => jsonResponse(200, []) });
    assert.deepEqual(await fetchOwnProjectPath(none.store.adapter, { fetch: none.upstream }), { ok: false, reason: "no-project" }, "a client with no project was sent to one");
    const several = await open({
      projects: () =>
        jsonResponse(200, [
          { id: PROJECT_ID, title: "One", status: "in_progress" },
          { id: "33333333-3333-4333-8333-333333333333", title: "Two", status: "in_progress" },
        ]),
    });
    assert.deepEqual(await fetchOwnProjectPath(several.store.adapter, { fetch: several.upstream }), { ok: false, reason: "no-project" }, "one of several projects was guessed");

    // A backend that cannot be asked is not "no project".
    const down = await open({ projects: () => { throw new Error("connection refused"); } });
    assert.deepEqual(await fetchOwnProjectPath(down.store.adapter, { fetch: down.upstream }), { ok: false, reason: "unreachable" }, "an unreachable backend was reported as an empty project list");
    const busy = await open({ projects: () => jsonResponse(200, [{ title: "no id" }]) });
    assert.deepEqual(await fetchOwnProjectPath(busy.store.adapter, { fetch: busy.upstream }), { ok: false, reason: "unreachable" }, "an answer that is not a list of projects was trusted");

    // A project id that is not one is refused before any request.
    const app = await open();
    for (const hostile of ["../../admin", "not-a-project", `${PROJECT_ID}?x=1`, "", "p2222", `${PROJECT_ID}/session`]) {
      assert.deepEqual(
        await fetchLandingProject(app.store.adapter, { projectId: hostile, fetch: app.upstream }),
        { ok: false, reason: "not-found" },
        `project id ${hostile} was asked for`,
      );
    }
    assert.equal(app.backendCalls.length, 0, "an invalid project id reached the backend");

    // The client's own project, read through the bridge with the session.
    assert.deepEqual(await fetchLandingProject(app.store.adapter, { projectId: PROJECT_ID, fetch: app.upstream }), {
      ok: true,
      project: { id: PROJECT_ID, title: "Warehouse reporting", status: "in_progress" },
    });
    assert.equal(app.backendCalls[0]?.headers.get("authorization")?.startsWith("Bearer "), true, "the project was asked for without the session");
    assert.equal(app.backendCalls[0]?.path, `/api/v1/projects/${PROJECT_ID}`);

    // Another client's project is not found: the backend's 404, which
    // does not say whether the id exists.
    const foreign = await open({ project: () => backendError(404, "not_found", "No such project.") });
    assert.deepEqual(await fetchLandingProject(foreign.store.adapter, { projectId: PROJECT_ID, fetch: foreign.upstream }), { ok: false, reason: "not-found" });

    // A backend that cannot answer a project is not "not found": it is
    // unknown, and so is an answer that is not a project.
    const outages: Array<NonNullable<NonNullable<Parameters<typeof createApp>[0]>["backend"]>["project"]> = [
      () => { throw new Error("connection refused"); },
      () => backendError(503, "service_unavailable", "down"),
      () => backendError(429, "too_many_requests", "busy"),
      () => new Response("<html/>", { status: 200 }),
      () => jsonResponse(200, { id: PROJECT_ID }),
      () => jsonResponse(200, { id: "not-a-uuid", title: "x", status: "in_progress" }),
      () => jsonResponse(200, [{ id: PROJECT_ID }]),
    ];
    for (const project of outages) {
      const broken = await open({ project });
      assert.deepEqual(
        await fetchLandingProject(broken.store.adapter, { projectId: PROJECT_ID, fetch: broken.upstream }),
        { ok: false, reason: "unreachable" },
        "a backend that could not answer a project was reported as not found",
      );
    }

    // A session the server refuses is neither: the page sends the
    // visitor back the way the shell does, and nothing reaches the backend.
    const stale = await open();
    stale.store.jar.set("sb-pytest-project-auth-token", "not-a-session");
    assert.deepEqual(await fetchLandingProject(stale.store.adapter, { projectId: PROJECT_ID, fetch: stale.upstream }), { ok: false, reason: "no-session" });
    assert.equal(stale.backendCalls.length, 0, "a forged session reached the backend");
  } finally {
    for (const app of opened) app.restore();
    restoreConsole();
  }
});
