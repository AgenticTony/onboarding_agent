// WO-03 AC-4 — copy is data, split one dictionary file per screen and
// composed by one index.
//
// Contract:
//   - one typed i18n module under src/i18n with useT() and an
//     interpolation helper
//   - every dictionary file under src/i18n/en/ is composed by the index
//     (a file the index does not import fails this test)
//   - a syntax-tree scanner walks all of src/ except src/i18n/en/ and
//     fails on hard-coded copy; the only opt-out is a trailing comment
//     that states a reason — an opt-out without a reason is itself a
//     finding

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync, writeFileSync, rmSync } from "node:fs";
import { join, extname, basename, relative } from "node:path";
import * as ReactDOMServer from "react-dom/server";
import * as React from "react";

import { scan, SOURCE_EXTS } from "./wo03_i18n";
import { interpolate, getDictionary } from "../src/i18n";
import { useT } from "../src/i18n/useT";

const APP_ROOT = join(import.meta.dirname, "..");
const SRC = join(APP_ROOT, "src");

/** Recursively list files under a directory. */
function walk(dir: string, exts: string[] = SOURCE_EXTS, acc: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, exts, acc);
    else if (exts.includes(extname(name))) acc.push(p);
  }
  return acc;
}

// ------------------------------------------------------------ scanner

/**
 * The reviewer's 21 crafted regressions. Every entry in `flagged` must
 * produce at least one finding; every entry in `clean` must produce
 * none. Grouped as one source file per scenario so line positions are
 * realistic.
 */
const FLAGGED: Array<[string, string]> = [
  ["jsx text with brackets", "<p>Total (excl. tax)</p>"],
  ["jsx text with equals", "<p>Sort order = newest</p>"],
  ["jsx text around an expression", "<p>Hello {items.map((i) => (<b>{i.name}</b>))} world</p>"],
  ["html entity in text", "<p>We&rsquo;ll be in touch</p>"],
  ["question mark inside text", "<p>Ready? Start now</p>"],
  ["lone word on its own line", "<Button>\n  Save\n</Button>"],
  ["two words on their own line", "<Card>\n  Draft project\n</Card>"],
  ["line ending in a question", "<p>Are you sure?</p>"],
  ["line ending in an exclamation", "<p>Something went wrong!</p>"],
  ["lowercase start", "<p>loading more results…</p>"],
  ["two Swedish words", "<p>Kom igång nu</p>"],
  ["unknown copy attribute", '<Badge text="New" />'],
  ["aria-placeholder copy", '<input aria-placeholder="Search projects" />'],
  ["capitalised literal in code", 'const label = "Save";'],
  ["sentence punctuation literal", 'const status = "saving…";'],
  ["fallback next to a dictionary read", "{t.x || \"fallback text here\"}"],
  ["conditional copy in braces", '<p>{open ? "less" : "more"}</p>'],
  ["text after a // inside an attribute", '<p className="x//y">Hard-coded text</p>'],
  ["copy after a /* inside a string", 'const href = "/docs/*";\n<p>Still scanned here</p>'],
  ["jsx text inside an attribute expression", '<Card header={<span>Project overview</span>} />'],
  ["jsx text inside title attribute expression", '<Button title={<em>Read this first</em>} />'],
  ["i18n-ok inside a string is not an opt-out", '<p title={"// i18n-ok: x"}>Hard coded text</p>'],
  ["i18n-ok at end of a string is not an opt-out", 'const note = "ends with // i18n-ok: yes";'],
];

const CLEAN: Array<[string, string]> = [
  ["module specifier", 'import { home } from "./en/home";'],
  ["tokens in code", 'const kind = "button"; const method = "GET"; const path = "/api/x"; const locale = "en";'],
  ["allowed attribute values", '<Button variant="outline" size="sm" />'],
  ["token aria attribute", '<div aria-expanded="true" aria-hidden="true" data-slot="card" />'],
  ["symbols only", "<p>— · → + %</p>"],
];

test("scanner proof: every crafted regression stays flagged", () => {
  for (const [name, sample] of FLAGGED) {
    const findings = scan(sample, "sample.tsx");
    assert.ok(findings.length > 0, `NOT FLAGGED (${name}) — scanner regression:\n${sample}`);
  }
  assert.equal(FLAGGED.length, 23, "the reviewer's case list shrank");
});

test("scanner proof: a .jsx file under src/ is walked and scanned", () => {
  const proof = join(SRC, "components", "__scanner_proof__.jsx");
  try {
    writeFileSync(proof, "export function X() {\n  return <p>Hard coded copy in a jsx file</p>;\n}\n");
    const files = walk(SRC).filter(
      (f) => !f.startsWith(join(SRC, "i18n", "en") + "/"),
    );
    assert.ok(files.includes(proof), ".jsx file not picked up by the walker");
    const findings = scan(readFileSync(proof, "utf8"), relative(APP_ROOT, proof));
    assert.ok(findings.length > 0, ".jsx file scanned but copy not flagged");
  } finally {
    rmSync(proof, { force: true });
  }
});

test("scanner proof: tokens and allowed attributes stay clean", () => {
  for (const [name, sample] of CLEAN) {
    const findings = scan(sample, "sample.tsx");
    assert.deepEqual(findings, [], `FLAGGED (${name}) — false positive:\n${sample}`);
  }
});

test("scanner proof: opt-out with a reason passes, without one fails", () => {
  const withReason = 'const label = "Save"; // i18n-ok: internal build label';
  assert.deepEqual(scan(withReason, "sample.tsx"), []);
  const withoutReason = 'const label = "Save"; // i18n-ok:';
  const findings = scan(withoutReason, "sample.tsx");
  assert.ok(
    findings.some((f) => f.includes("states no reason")),
    `bare opt-out not flagged: ${findings.join("; ")}`,
  );
  // An i18n-ok inside a string is not an opt-out.
  const imposter = 'const note = "i18n-ok: totally fine";\nconst demo = "Save";';
  assert.ok(scan(imposter, "sample.tsx").length > 0, "string imposter suppressed findings");
});

test("no hard-coded copy anywhere in src/ except the dictionaries", () => {
  const files = walk(SRC).filter(
    (f) => !f.startsWith(join(SRC, "i18n", "en") + "/"),
  );
  assert.ok(files.length > 0, "no source files found under src/");
  const findings = files.flatMap((f) => scan(readFileSync(f, "utf8"), relative(APP_ROOT, f)));
  assert.deepEqual(findings, [], "hard-coded copy found:\n" + findings.join("\n"));
});

// ------------------------------------------------------ dictionaries

test("every dictionary file under i18n/en/ is composed by the index", async () => {
  const dictDir = join(SRC, "i18n", "en");
  const files = readdirSync(dictDir).filter((f) => extname(f) === ".ts" && !f.startsWith("_"));
  assert.ok(files.length > 0, "no dictionary files under i18n/en/");
  const composed = getDictionary("en") as Record<string, unknown>;
  for (const file of files) {
    const mod = (await import(`../src/i18n/en/${basename(file, ".ts")}.ts`)) as Record<string, unknown>;
    for (const [key, value] of Object.entries(mod)) {
      assert.ok(
        key in composed,
        `dictionary file en/${file} is not composed by the index: key "${key}" is missing from the composed dictionary`,
      );
      assert.deepEqual(composed[key], value, `composed value for "${key}" differs from en/${file}`);
    }
  }
});

test("the placeholder page has its own dictionary file", () => {
  const dictDir = join(SRC, "i18n", "en");
  const files = readdirSync(dictDir).filter((f) => extname(f) === ".ts");
  assert.ok(files.includes("home.ts"), "no home.ts dictionary for the placeholder page");
  const home = getDictionary("en").home as Record<string, string>;
  for (const [key, value] of Object.entries(home)) {
    assert.equal(typeof value, "string", `home.${key} is not a string`);
    assert.ok(value.length > 0, `home.${key} is empty`);
  }
});

// ------------------------------------------------- helpers and useT()

test("interpolate replaces named parameters and rejects a mismatch", () => {
  assert.equal(interpolate("Hello {name}", { name: "Sara" }), "Hello Sara");
  assert.equal(interpolate("{a} and {b}", { a: 1, b: 2 }), "1 and 2");
  assert.throws(() => interpolate("Hello {name}", {}), /name/);
  assert.throws(() => interpolate("Hello {name}", { name: "x", extra: "y" }), /extra/);
});

test("useT() returns the composed dictionary (client hook)", () => {
  function Probe(): React.ReactElement {
    const t = useT();
    return React.createElement("p", null, t.home.title);
  }
  const markup = ReactDOMServer.renderToStaticMarkup(React.createElement(Probe));
  const title = getDictionary("en").home.title;
  assert.ok(markup.includes(title), `rendered "${markup}", expected the dictionary title`);
});

test("the page reads its copy from the dictionary", () => {
  const page = readFileSync(join(SRC, "app", "page.tsx"), "utf8");
  assert.match(page, /from ["']@\/i18n/, "page.tsx does not import the i18n module");
  const layout = readFileSync(join(SRC, "app", "layout.tsx"), "utf8");
  assert.match(layout, /from ["']@\/i18n/, "layout.tsx does not import the i18n module");
});
