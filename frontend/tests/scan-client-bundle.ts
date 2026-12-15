/**
 * Scan the production client bundle for what must never reach the browser.
 *
 * Run it after a build, from `frontend/`:
 *
 *     node --import tsx tests/scan-client-bundle.ts
 *
 * CI runs it after the Build step, with a canary value for every server-only
 * setting, so the build is checked for what it must not contain. It fails on
 * the value of any `PORTAL_*` variable that is set in its environment, on the
 * bridge's two header names, and on the auth library's own code. A failure
 * names the file and the setting, never the value.
 *
 * Exit status: 0 when nothing is found, 1 when something is, and 1 when there
 * is no build output to scan.
 */

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const APP_ROOT = join(import.meta.dirname, "..");
const STATIC_DIR = join(APP_ROOT, ".next", "static");

/** What belongs to server code only: the bridge's headers and the auth library. */
const FORBIDDEN_MARKERS: ReadonlyArray<readonly [string, string]> = [
  ["the bridge's client-address header name", "x-portal-client-address"],
  ["the bridge's secret header name", "x-portal-bridge-secret"],
  ["the auth library's module scope", "@supabase/"],
  ["the auth service's own host", "supabase.co"],
];

/**
 * Values shorter than this are too common in code to mean a leak: `dev`, `0`,
 * `test`, `production`.
 */
const MIN_VALUE_LENGTH = 12;

/** Every file under the bundle, whatever its extension. */
function filesUnder(directory: string): string[] {
  const found: string[] = [];
  for (const entry of readdirSync(directory)) {
    const path = join(directory, entry);
    if (statSync(path).isDirectory()) found.push(...filesUnder(path));
    else found.push(path);
  }
  return found;
}

/** The `PORTAL_*` variables set in this environment, as needles. */
function settingNeedles(): Array<readonly [string, string]> {
  const needles: Array<readonly [string, string]> = [];
  for (const [name, raw] of Object.entries(process.env)) {
    const value = (raw ?? "").trim();
    if (name.startsWith("PORTAL_") && value.length >= MIN_VALUE_LENGTH) {
      needles.push([name, value]);
    }
  }
  return needles;
}

if (!existsSync(STATIC_DIR)) {
  console.error(
    "scan-client-bundle: no build output at frontend/.next/static; run npm run build first",
  );
  process.exit(1);
}

const files = filesUnder(STATIC_DIR);
const needles = settingNeedles();
const problems: string[] = [];
for (const path of files) {
  const shown = path.slice(APP_ROOT.length + 1);
  const text = readFileSync(path, "utf8");
  for (const [name, value] of needles) {
    if (text.includes(value)) problems.push(`${shown}: holds the value of ${name}`);
  }
  const lowered = text.toLowerCase();
  for (const [label, marker] of FORBIDDEN_MARKERS) {
    if (lowered.includes(marker)) problems.push(`${shown}: holds ${label}`);
  }
}

if (problems.length > 0) {
  console.error(
    `scan-client-bundle: ${problems.length} server-only value(s) found in the client bundle:`,
  );
  for (const problem of problems) console.error(`  - ${problem}`);
  process.exit(1);
}
console.log(
  `scan-client-bundle: nothing server-only in ${files.length} client files `
    + `(${needles.length} setting value(s) and ${FORBIDDEN_MARKERS.length} markers checked)`,
);
