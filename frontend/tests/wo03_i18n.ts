/**
 * The hard-coded-copy scanner used by `tests/wo03_i18n.test.ts`.
 *
 * Parses each file with the TypeScript compiler API and walks the syntax
 * tree, so it sees what the compiler sees instead of guessing from lines.
 * The line-based version this replaces missed most real copy (text with
 * brackets, text around expressions, entities, lone words, unknown copy
 * attributes, conditionals), and a `/*` inside a string blinded it to the
 * rest of the file.
 *
 * What is flagged:
 *   - JSX text nodes that contain a letter (any language), after
 *     collapsing whitespace. Pure symbols, numbers and the tokens in
 *     ALLOWED_TEXT stay allowed.
 *   - JSX attributes deny-by-default: any attribute not in ALLOWED_ATTRS
 *     (and not `data-*` or a token-valued `aria-*`) whose value carries a
 *     string literal, a template literal with text, or a conditional
 *     containing string literals. `aria-label` and friends carry copy and
 *     are denied.
 *   - String and template literals elsewhere: flagged when they read as
 *     copy — two or more words, a capitalised single word, or sentence
 *     punctuation. Tokens such as "button", "GET", "/api/x", "en" and
 *     module specifiers pass. Inside JSX braces (`{open ? "less" :
 *     "more"}`) any literal with letters is copy. String arguments of
 *     `cva(...)` are class lists, not copy.
 *
 * The only opt-out is a trailing comment that states a reason; the reason
 * is mandatory, and an opt-out without one is itself a finding.
 */
import ts from "typescript";

/**
 * Every script extension the source tests walk. `allowJs` is false, but a
 * stray .js/.jsx/.mjs under src/ must never escape the scans either.
 */
export const SOURCE_EXTS = [".ts", ".tsx", ".js", ".jsx", ".mjs"];

/** Tokens that read the same in every language. */
const ALLOWED_TEXT = new Set(["—", "·", "•", "→", "/", "+", "…", "%"]);

/** JSX attribute names that never carry user-facing copy. */
const ALLOWED_ATTRS = new Set([
  "className",
  "variant",
  "size",
  "type",
  "name",
  "id",
  "key",
  "htmlFor",
  "href",
  "src",
  "action",
  "method",
  "target",
  "rel",
  "role",
  "step",
  "min",
  "max",
  "pattern",
  "autoComplete",
  "inputMode",
  "dir",
  "lang",
  "width",
  "height",
  "tabIndex",
]);

/** `aria-*` names that carry copy; every other `aria-*` takes token values. */
const COPY_ARIA = /^aria-(?:label|placeholder|valuetext|roledescription|description)$/;

function attributeAllowed(name: string): boolean {
  return (
    ALLOWED_ATTRS.has(name) ||
    name.startsWith("data-") ||
    (name.startsWith("aria-") && !COPY_ARIA.test(name))
  );
}

/** Collapse all whitespace runs to single spaces and trim. */
function collapse(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** Any letter in any language (covers åäö and the rest). */
function hasLetters(text: string): boolean {
  return /\p{L}/u.test(text);
}

/** Sentence-ending punctuation that marks a string as prose. */
const SENTENCE_PUNCTUATION = /[.!?…]/;

/**
 * Does a literal outside JSX read as copy rather than a token?
 * "button", "GET", "/api/x", "en" and module specifiers stay clean;
 * "Save", "saving…", "fallback text here" read as copy. All-caps words
 * (GET, POST) are tokens, Capitalised words (Save) are copy.
 */
function readsAsCopy(text: string): boolean {
  const collapsed = collapse(text);
  if (!collapsed || ALLOWED_TEXT.has(collapsed)) return false;
  const words = collapsed.split(" ").filter((w) => w.length > 0);
  if (words.length >= 2) return true;
  const word = words[0] ?? "";
  if (/^\p{Lu}\p{Ll}/u.test(word)) return true;
  return SENTENCE_PUNCTUATION.test(collapsed);
}

/** The static text of a template literal (head plus literal spans). */
function staticText(node: ts.TemplateLiteral): string {
  if (ts.isNoSubstitutionTemplateLiteral(node)) return node.text;
  let text = node.head.text;
  for (const span of node.templateSpans) text += span.literal.text;
  return text;
}

/**
 * Scan one source file for hard-coded user-facing copy.
 *
 * @param source - The file's full text.
 * @param file - The file's path, used in findings.
 * @returns One finding per offence, as `file:line: snippet`.
 */
export function scan(source: string, file: string): string[] {
  const findings: string[] = [];

  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const lineOfPos = (pos: number): number => sf.getLineAndCharacterOfPosition(pos).line;
  const lineOf = (node: ts.Node): number => lineOfPos(node.getStart(sf));
  const where = (node: ts.Node): string =>
    `${file}:${lineOf(node) + 1}: ${source.slice(node.getStart(sf), node.end).slice(0, 80)}`;

  // Line-indexed opt-outs, read from the parse tree's real comment ranges
  // only (a string literal that merely looks like the comment is not an
  // opt-out — the parser, not a raw line pattern, decides what is a
  // comment). The reason is mandatory.
  const optOut = new Map<number, boolean>(); // line -> reason present?
  const collectComments = (node: ts.Node): void => {
    const ranges = [
      ...(ts.getLeadingCommentRanges(source, node.pos) ?? []),
      ...(ts.getTrailingCommentRanges(source, node.end) ?? []),
    ];
    for (const range of ranges) {
      const text = source.slice(range.pos, range.end).replace(/^[/*]+\s*/, "").replace(/\s*\*\/$/, "");
      const m = text.match(/^i18n-ok(?::(.*))?$/);
      if (m) {
        const line = lineOfPos(range.pos);
        optOut.set(line, Boolean(m[1]?.trim()));
        if (!m[1]?.trim()) findings.push(`${file}:${line + 1}: opt-out comment states no reason`);
      }
    }
    ts.forEachChild(node, collectComments);
  };
  collectComments(sf);

  const exempt = (node: ts.Node): boolean => optOut.get(lineOf(node)) === true;

  /** Flag a literal-bearing node under the copy rules for its context. */
  const flagLiteral = (node: ts.StringLiteral | ts.TemplateLiteral, inJsx: boolean): void => {
    if (exempt(node)) return;
    const text = ts.isTemplateExpression(node) || ts.isNoSubstitutionTemplateLiteral(node)
      ? staticText(node)
      : node.text;
    if (inJsx ? hasLetters(text) : readsAsCopy(text)) findings.push(where(node));
  };

  const visit = (node: ts.Node, inJsx: boolean): void => {
    if (
      (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) &&
      (node.text === "use client" || node.text === "use strict")
    ) {
      return; // prologue directives are code, not copy
    }
    if (ts.isJsxText(node)) {
      const text = collapse(node.text);
      if (text && hasLetters(text) && !ALLOWED_TEXT.has(text) && !exempt(node)) {
        findings.push(where(node));
      }
      return;
    }
    if (ts.isJsxAttribute(node)) {
      const name = ts.isIdentifier(node.name) ? node.name.text : node.name.getText(sf);
      // A denied attribute's expression is scanned as JSX: text inside
      // header={<span>Project overview</span>} is copy, literals in
      // conditionals are copy, and nested elements get the full rules.
      if (!attributeAllowed(name) && node.initializer && !exempt(node)) {
        visit(node.initializer, true);
      }
      return; // allowed attributes carry code (class lists), not copy
    }
    if (ts.isStringLiteral(node) || ts.isTemplateLiteral(node)) {
      flagLiteral(node, inJsx);
      return;
    }
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === "cva") {
      return; // class-variance-authority arguments are class lists
    }
    // Module specifiers and prologue directives are code, not copy.
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node) || ts.isImportTypeNode(node)) {
      return;
    }
    if (
      ts.isCallExpression(node) &&
      ((node.expression.kind === ts.SyntaxKind.ImportKeyword) ||
        (ts.isIdentifier(node.expression) && node.expression.text === "require"))
    ) {
      return;
    }
    // Inside JSX children and braces a literal renders, so any letters
    // make it copy; the plain-code rules apply everywhere else.
    const childrenAreJsx = inJsx || ts.isJsxElement(node) || ts.isJsxFragment(node) || ts.isJsxExpression(node);
    node.forEachChild((child) => visit(child, childrenAreJsx));
  };

  visit(sf, false);
  return [...new Set(findings)];
}
