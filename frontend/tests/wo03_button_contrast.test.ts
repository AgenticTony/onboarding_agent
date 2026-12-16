// WO-03 — filled buttons keep WCAG contrast on hover.
//
// The default and destructive Button variants fill with --accent and
// --danger and label with --ink-inverted. Their hover states used to
// lighten the fill (bg-accent/90, bg-danger/90), letting the page show
// through until the label fell below 4.5:1 — a failure of WCAG 2.2
// SC 1.4.3 (Minimum) Contrast, which applies to text shown while the
// pointer rests on an object just as much as to text at rest.
//
// This test pins the whole chain a regression can break, simulated
// page or none: the tokens in src/app/globals.css, their registration
// under @theme inline (without which the hover utility resolves to
// nothing), and the classes button.tsx actually renders for the two
// filled variants. The formulas, from the source documents and
// nowhere else:
//
//   - Contrast ratio (L1 + 0.05) / (L2 + 0.05) and relative luminance
//     L = 0.2126 R + 0.7152 G + 0.0722 B over sRGB channels
//     linearised with the 0.04045 threshold:
//     W3C, "Understanding Success Criterion 1.4.3 Contrast (Minimum)",
//     glossary definitions of contrast ratio and relative luminance,
//     WCAG 2.2 (w3.org/WAI/WCAG22/Understanding/contrast-minimum).
//     Values are compared unrounded, as that document requires.
//   - OKLCH to OKLab (a = C cos h, b = C sin h) and OKLab to linear
//     sRGB (the 2021-01-25 matrices):
//     Björn Ottosson, "A perceptual color space for image processing"
//     (bottosson.github.io/posts/oklab), the colour space CSS Color 4
//     specifies for oklch().
//
// Colours are quantised to 8-bit sRGB before the luminance is taken,
// because that is what a display shows and what a browser hands to
// axe-core's color-contrast rule; out-of-gamut channels are clamped,
// the way a rendered pixel is.

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { buttonVariants } from "../src/components/ui/button";

const globalsCssPath = join(import.meta.dirname, "..", "src", "app", "globals.css");

/** The minimum SC 1.4.3 asks of text this size, at rest and on hover. */
const MINIMUM_RATIO = 4.5;

type Oklch = { L: number; C: number; h: number };

/** OKLab to linear sRGB, matrices from bottosson.github.io/posts/oklab. */
function oklabToLinearSrgb(L: number, a: number, b: number): [number, number, number] {
  const l_ = L + 0.3963377774 * a + 0.2158037573 * b;
  const m_ = L - 0.1055613458 * a - 0.0638541728 * b;
  const s_ = L - 0.0894841775 * a - 1.291485548 * b;
  const l = l_ ** 3;
  const m = m_ ** 3;
  const s = s_ ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
}

/** An OKLCH colour as the 8-bit sRGB a display renders it. */
function oklchToSrgb255({ L, C, h }: Oklch): [number, number, number] {
  const rad = (h * Math.PI) / 180;
  const linear = oklabToLinearSrgb(L, C * Math.cos(rad), C * Math.sin(rad));
  return linear.map((channel) => {
    const clipped = Math.min(1, Math.max(0, channel));
    const encoded =
      clipped <= 0.0031308 ? 12.92 * clipped : 1.055 * clipped ** (1 / 2.4) - 0.055;
    return Math.round(Math.min(1, Math.max(0, encoded)) * 255);
  }) as [number, number, number];
}

/** WCAG 2.2 relative luminance of an 8-bit sRGB colour. */
function relativeLuminance([r, g, b]: [number, number, number]): number {
  const channel = (eightBit: number) => {
    const s = eightBit / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

/** WCAG 2.2 contrast ratio of two 8-bit sRGB colours. */
function contrastRatio(a: [number, number, number], b: [number, number, number]): number {
  const first = relativeLuminance(a);
  const second = relativeLuminance(b);
  return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
}

/** globals.css with block comments stripped, so a commented-out
 *  declaration cannot pass for a live one. */
function readGlobalsStripped(): string {
  return readFileSync(globalsCssPath, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
}

/** The body of a `selector { … }` block, failing clearly when absent. */
function cssBlock(css: string, selector: string): string {
  const match = css.match(new RegExp(`${selector.replace(/[{}]/g, "\\$&")}\\s*\\{([^}]*)\\}`));
  assert.ok(match, `no ${selector} block found in globals.css`);
  return match[1] ?? "";
}

/** The oklch() tokens declared in globals.css' :root block, by name. */
function readTokens(): Map<string, Oklch> {
  const root = cssBlock(readGlobalsStripped(), ":root");
  const tokens = new Map<string, Oklch>();
  const pattern = /--([a-z-]+):\s*oklch\(([\d.]+)\s+([\d.]+)\s+([\d.]+)\)/g;
  for (const match of root.matchAll(pattern)) {
    const [, name, L, C, h] = match;
    if (name === undefined || L === undefined || C === undefined || h === undefined) {
      continue;
    }
    tokens.set(name, { L: Number(L), C: Number(C), h: Number(h) });
  }
  return tokens;
}

/** The `--color-*: var(--*)` registrations in the @theme inline block. */
function readThemeRegistrations(): Map<string, string> {
  const block = cssBlock(readGlobalsStripped(), "@theme inline");
  const registrations = new Map<string, string>();
  const pattern = /--([a-z-]+):\s*var\(--([a-z-]+)\)/g;
  for (const match of block.matchAll(pattern)) {
    const [, themeName, tokenName] = match;
    if (themeName === undefined || tokenName === undefined) continue;
    registrations.set(themeName, tokenName);
  }
  return registrations;
}

const describe = (colour: [number, number, number]) =>
  `#${colour.map((v) => v.toString(16).padStart(2, "0")).join("")}`;

function assertLabelContrast(
  tokens: Map<string, Oklch>,
  labelToken: string,
  fillToken: string,
): number {
  const label = tokens.get(labelToken);
  const fill = tokens.get(fillToken);
  assert.ok(label, `token --${labelToken} is missing from globals.css`);
  assert.ok(fill, `token --${fillToken} is missing from globals.css`);
  const labelRgb = oklchToSrgb255(label);
  const fillRgb = oklchToSrgb255(fill);
  const ratio = contrastRatio(labelRgb, fillRgb);
  assert.ok(
    ratio >= MINIMUM_RATIO,
    `--${labelToken} on --${fillToken} is ${ratio.toFixed(3)}:1, below the ${MINIMUM_RATIO}:1 ` +
      `minimum of SC 1.4.3 (${describe(labelRgb)} on ${describe(fillRgb)})`,
  );
  return ratio;
}

test("the hover fill tokens exist and are darker than their rest colours", () => {
  const tokens = readTokens();
  for (const [rest, hover] of [
    ["accent", "accent-hover"],
    ["danger", "danger-hover"],
  ] as const) {
    const restToken = tokens.get(rest);
    const hoverToken = tokens.get(hover);
    assert.ok(restToken, `token --${rest} is missing from globals.css`);
    assert.ok(
      hoverToken,
      `token --${hover} is missing from globals.css — the ${rest} button has no hover fill of ` +
        `its own, so it falls back to /90 opacity, which lightens the fill and drops the label ` +
        `below 4.5:1`,
    );
    assert.ok(
      hoverToken.L < restToken.L,
      `--${hover} (L ${hoverToken.L}) must be darker than --${rest} (L ${restToken.L}): the ` +
        `button must still change on hover and its contrast must rise, not fall`,
    );
  }
});

test("the hover fill tokens are registered as theme colours", () => {
  const registrations = readThemeRegistrations();
  for (const hover of ["accent-hover", "danger-hover"] as const) {
    const themeName = `color-${hover}`;
    assert.equal(
      registrations.get(themeName),
      hover,
      registrations.has(themeName)
        ? `--${themeName} must resolve to var(--${hover}), found var(--${registrations.get(themeName)})`
        : `--${themeName}: var(--${hover}) is missing from the @theme inline block — the ` +
          `hover:bg-${hover} utility would resolve to nothing and the button would not change ` +
          `on hover`,
    );
  }
});

test("the default filled button keeps 4.5:1 at rest and on hover", () => {
  const tokens = readTokens();
  assertLabelContrast(tokens, "ink-inverted", "accent");
  assertLabelContrast(tokens, "ink-inverted", "accent-hover");
});

test("the destructive filled button keeps 4.5:1 at rest and on hover", () => {
  const tokens = readTokens();
  assertLabelContrast(tokens, "ink-inverted", "danger");
  assertLabelContrast(tokens, "ink-inverted", "danger-hover");
});

test("the filled variants hover with the hover tokens, at full opacity", () => {
  for (const [variant, hoverClass] of [
    ["default", "hover:bg-accent-hover"],
    ["destructive", "hover:bg-danger-hover"],
  ] as const) {
    const classes = buttonVariants({ variant }).split(/\s+/);
    assert.ok(
      classes.includes(hoverClass),
      `the ${variant} variant must carry ${hoverClass}; its classes are ` +
        `"${classes.join(" ")}" — a missing or /90 hover lightens the fill and drops the label ` +
        `below 4.5:1`,
    );
    assert.doesNotMatch(
      classes.join(" "),
      /hover:bg-(?:accent|danger)(?:-hover)?\//,
      `the ${variant} variant must not fade its hover fill with an opacity modifier`,
    );
  }
});
