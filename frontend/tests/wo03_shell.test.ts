// WO-03 AC-2 — the shell: tokens, cn() and the five primitives.
//
// Contract:
//   - design tokens exist as CSS variables in globals.css, declared the
//     Tailwind v4 way (a :root block plus @theme mappings that generate
//     the utilities the primitives use)
//   - cn() composes and merges classes
//   - Button, Input, Label, Card and Alert render with token classes,
//     compose a consumer className, and support their variants
//   - no primitive inlines a colour (no arbitrary values, no raw palette
//     classes, no style attribute with a colour)
//   - the source tree carries no type escapes, no NEXT_PUBLIC_ variable,
//     no next/font/google import and no fetch call
//
// Tests import the real components and render them with react-dom/server;
// there is no document object model in this order (WO-08 adds one).

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, extname } from "node:path";
import * as ReactDOMServer from "react-dom/server";
import * as React from "react";

import { SOURCE_EXTS } from "./wo03_i18n";
import { cn } from "../src/lib/utils/cn";
import { Button } from "../src/components/ui/button";
import { Input } from "../src/components/ui/input";
import { Label } from "../src/components/ui/label";
import { Card, CardHeader, CardTitle, CardDescription, CardContent, CardFooter } from "../src/components/ui/card";
import { Alert, AlertTitle, AlertDescription } from "../src/components/ui/alert";

const APP_ROOT = join(import.meta.dirname, "..");
const SRC = join(APP_ROOT, "src");

const globalsCss = readFileSync(join(SRC, "app", "globals.css"), "utf8");

/** Recursively list source files under a directory, every script extension. */
function walk(dir: string, acc: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, acc);
    else if (SOURCE_EXTS.includes(extname(name))) acc.push(p);
  }
  return acc;
}

const render = (element: React.ReactElement): string => ReactDOMServer.renderToStaticMarkup(element);

// ---------------------------------------------------------------- cn()

test("cn composes conditional classes and merges conflicting tailwind classes", () => {
  assert.equal(cn("px-2", "px-4"), "px-4");
  assert.equal(cn("flex", false && "hidden", undefined, "items-center"), "flex items-center");
  assert.equal(cn("bg-accent", "bg-danger"), "bg-danger");
});

// ------------------------------------------------------------- tokens

test("globals.css declares the design tokens as CSS variables with @theme mappings", () => {
  for (const token of [
    "--surface",
    "--surface-raised",
    "--ink",
    "--ink-muted",
    "--line",
    "--accent",
    "--ink-inverted",
    "--success",
    "--warning",
    "--danger",
    "--ring",
  ]) {
    assert.match(globalsCss, new RegExp(`${token}\\s*:`), `token ${token} missing from :root`);
  }
  // The Tailwind v4 bridge: theme variables mapped onto the tokens so a
  // theme is a swap of the :root variables.
  for (const mapping of ["--color-surface", "--color-ink", "--color-line", "--color-accent", "--color-danger"]) {
    assert.match(globalsCss, new RegExp(`${mapping}\\s*:\\s*var\\(--`), `${mapping} not mapped in @theme`);
  }
  // Radius and type scale tokens exist.
  assert.match(globalsCss, /--radius-[a-z]+\s*:/, "no radius token declared");
  assert.match(globalsCss, /--text-[a-z-]+\s*:/, "no type-scale token declared");
  // A system font stack, not a hosted font.
  assert.match(globalsCss, /--font-sans\s*:\s*system-ui/, "font stack is not the system stack");
});

// ---------------------------------------------------------- primitives

test("Button renders with token classes and its variants change them", () => {
  const base = render(React.createElement(Button, null, "Continue"));
  assert.match(base, /data-slot="button"/);
  assert.match(base, /bg-accent/);
  assert.match(base, /text-ink-inverted/);
  assert.match(base, /type="button"/, "a Button must default to type=button so it never submits a form by accident");
  const submit = render(React.createElement(Button, { type: "submit" }, "Continue"));
  assert.match(submit, /type="submit"/);

  const destructive = render(React.createElement(Button, { variant: "destructive" }, "Delete"));
  assert.match(destructive, /bg-danger/);
  assert.doesNotMatch(destructive, /bg-accent/);

  const outline = render(React.createElement(Button, { variant: "outline" }, "Cancel"));
  assert.match(outline, /border-line/);

  for (const variant of ["secondary", "ghost", "link"] as const) {
    const markup = render(React.createElement(Button, { variant }, "x"));
    assert.notEqual(markup, base, `variant ${variant} renders like the default`);
  }

  const small = render(React.createElement(Button, { size: "sm" }, "x"));
  assert.match(small, /h-9/, 'size "sm" must render h-9');
  assert.match(base, /h-10/, 'default size must render h-10');
  const icon = render(React.createElement(Button, { size: "icon" }, "x"));
  assert.match(icon, /size-10/, 'size "icon" must render size-10');
});

test("Button composes a consumer className without losing the base", () => {
  const markup = render(React.createElement(Button, { className: "w-full" }, "Continue"));
  assert.match(markup, /w-full/);
  assert.match(markup, /bg-accent/);
});

test("Button asChild renders the child element with the button classes", () => {
  const markup = render(
    React.createElement(Button, { asChild: true }, React.createElement("a", { href: "/start" }, "Start")),
  );
  assert.match(markup, /^<a /);
  assert.match(markup, /href="\/start"/);
  assert.match(markup, /data-slot="button"/);
});

test("Input renders with token classes and composes a consumer className", () => {
  const markup = render(React.createElement(Input, { className: "max-w-sm" }));
  assert.match(markup, /<input /);
  assert.match(markup, /data-slot="input"/);
  assert.match(markup, /border-line/);
  assert.match(markup, /bg-surface-raised/);
  assert.match(markup, /max-w-sm/);
});

test("Label renders a label element bound to a control", () => {
  const markup = render(React.createElement(Label, { htmlFor: "email" }, "Email"));
  assert.match(markup, /<label /);
  assert.match(markup, /for="email"/);
  assert.match(markup, /text-ink/);
});

test("Card parts render with token classes", () => {
  const markup = render(
    React.createElement(
      Card,
      null,
      React.createElement(
        CardHeader,
        null,
        React.createElement(CardTitle, null, "Title"),
        React.createElement(CardDescription, null, "Description"),
      ),
      React.createElement(CardContent, null, "Body"),
      React.createElement(CardFooter, null, "Footer"),
    ),
  );
  assert.match(markup, /data-slot="card"/);
  assert.match(markup, /data-slot="card-header"/);
  assert.match(markup, /data-slot="card-title"/);
  assert.match(markup, /data-slot="card-description"/);
  assert.match(markup, /data-slot="card-content"/);
  assert.match(markup, /data-slot="card-footer"/);
  assert.match(markup, /bg-surface-raised/);
  assert.match(markup, /rounded-card/);
});

test("Alert renders its variants with token classes", () => {
  const info = render(
    React.createElement(Alert, null, React.createElement(AlertTitle, null, "Heads up"), React.createElement(AlertDescription, null, "Detail")),
  );
  assert.match(info, /data-slot="alert"/);
  assert.match(info, /text-ink/);

  const danger = render(
    React.createElement(Alert, { variant: "destructive" }, React.createElement(AlertTitle, null, "Failed"), React.createElement(AlertDescription, null, "Detail")),
  );
  assert.match(danger, /text-danger|border-danger/);
});

test("rendered primitives never inline a colour", () => {
  const every = [
    render(React.createElement(Button, null, "x")),
    render(React.createElement(Input)),
    render(React.createElement(Label, null, "x")),
    render(React.createElement(Card, null, "x")),
    render(React.createElement(Alert, null, "x")),
  ];
  for (const markup of every) {
    assert.doesNotMatch(markup, /style="[^"]*colou?r/i, "style attribute with a colour");
    assert.doesNotMatch(markup, /#[0-9a-fA-F]{3,8}\b/, "hex colour in markup");
  }
});

// ------------------------------------------------------ source scans

/** A raw Tailwind palette colour, named or numbered, in any utility position. */
const RAW_PALETTE =
  /\b(?:bg|text|border|ring|fill|stroke|from|via|to|outline|decoration|divide|accent|caret|shadow)-(?:(?:red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|slate|gray|zinc|neutral|stone)-\d{2,3}|white|black)\b/;
/** Colour names that stay allowed as bare arbitrary values. */
const ALLOWED_BARE = new Set(["transparent", "current", "currentColor", "inherit"]);
/** A colour-taking utility with a bracketed value: bg-[#0c0c0c], bg-[white]. */
const COLOUR_UTILITY =
  /\b(?:bg|text|border|ring|fill|stroke|from|via|to|outline|decoration|divide|accent|caret|shadow)-\[([^\]]+)\]/g;
/** Does the string contain an arbitrary value that spells a colour? */
function arbitraryColour(value: string): boolean {
  for (const m of value.matchAll(COLOUR_UTILITY)) {
    const inner = m[1] ?? "";
    if (/^(?:#|rgb|oklch|hsl)/.test(inner)) return true;
    if (/^[a-z]+%$/.test(inner)) return true;
    if (/^[a-z]+$/i.test(inner) && !ALLOWED_BARE.has(inner)) return true;
  }
  return false;
}
/** A style attribute whose object names a colour — matched across lines. */
const STYLE_COLOUR =
  /style\s*=\s*\{\{[^}]*["']?(?:color|backgroundColor|borderColor|outlineColor|textDecorationColor|fill|stroke)["']?\s*:/;

test("no raw palette colour, colour arbitrary value or colour style in app/ or components/", () => {
  for (const dir of [join(SRC, "app"), join(SRC, "components")]) {
    for (const file of walk(dir)) {
      const src = readFileSync(file, "utf8");
      src.split("\n").forEach((line, i) => {
        assert.ok(!RAW_PALETTE.test(line), `${file}:${i + 1} raw palette colour`);
        assert.ok(!arbitraryColour(line), `${file}:${i + 1} colour arbitrary value`);
      });
      // The style check reads the whole file: a style object written over
      // several lines still names its colour.
      assert.ok(!STYLE_COLOUR.test(src), `${file}: style attribute with a colour`);
    }
  }
});

test("no arbitrary value at all inside a primitive", () => {
  for (const file of walk(join(SRC, "components"))) {
    const src = readFileSync(file, "utf8");
    src.split("\n").forEach((line, i) => {
      assert.ok(!/-\[/.test(line), `${file}:${i + 1} arbitrary value in a primitive`);
    });
  }
});

test("every eslint-disable directive states a reason", () => {
  // This test file is exempt from its own scan: the pattern it looks for
  // appears here as data.
  const self = join(APP_ROOT, "tests", "wo03_shell.test.ts");
  const roots = [
    ...walk(SRC),
    ...walk(join(APP_ROOT, "tests")),
    join(APP_ROOT, "next.config.ts"),
  ].filter((f) => f !== self);
  for (const file of roots) {
    const src = readFileSync(file, "utf8");
    src.split("\n").forEach((line, i) => {
      if (!/eslint-disable/.test(line)) return;
      assert.match(
        line,
        /--\s*\S/,
        `${file}:${i + 1}: eslint-disable without a reason (add "-- <reason>")`,
      );
    });
  }
});

test("the source tree carries no type escape", () => {
  const escapes = [/@ts-ignore/, /@ts-expect-error/, /\bas any\b/, /:\s*any\b/, /<any>/];
  for (const file of walk(SRC)) {
    const src = readFileSync(file, "utf8");
    escapes.forEach((re) =>
      assert.ok(!re.test(src), `${file} matches ${re}`),
    );
  }
  const nextConfig = readFileSync(join(APP_ROOT, "next.config.ts"), "utf8");
  escapes.forEach((re) => assert.ok(!re.test(nextConfig), `next.config.ts matches ${re}`));
});

test("no NEXT_PUBLIC_ variable and no next/font/google import", () => {
  /** Comments may document the rule; code may not break it. */
  const stripComments = (src: string): string =>
    src
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .replace(/(^|[^:'"`])\/\/.*$/gm, "$1");
  // WO-08: `src/lib/api/` is the one place that may call fetch — the API
  // bridge and `apiFetch()`. Its own test scans the same rule for all
  // of src/ (tests/wo08_apifetch.test.ts).
  const apiDir = join(SRC, "lib", "api");
  for (const file of [...walk(SRC), join(APP_ROOT, "next.config.ts")]) {
    const src = stripComments(readFileSync(file, "utf8"));
    assert.ok(!src.includes("NEXT_PUBLIC_"), `${file} references NEXT_PUBLIC_`);
    assert.ok(!src.includes("next/font/google"), `${file} imports next/font/google`);
    assert.ok(!src.includes("googleapis"), `${file} references googleapis`);
    if (file.startsWith(`${apiDir}/`)) continue;
    assert.ok(!src.includes("fetch("), `${file} calls fetch outside src/lib/api/`);
  }
});
