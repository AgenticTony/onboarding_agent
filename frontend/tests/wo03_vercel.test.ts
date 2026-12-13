// WO-03 AC-3 — the deployment contract, pinned twice.
//
// Vercel runs functions in iad1 (Washington, D.C., USA) by default; only
// this file and this test keep client traffic in Europe. The test reads
// frontend/vercel.json — Vercel applies the file from the project's Root
// Directory, which for this repository is frontend/ — and fails, naming
// exactly what is wrong, if the region is absent or different, or if any
// baseline security header is missing or changed.

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const vercelJsonPath = join(import.meta.dirname, "..", "vercel.json");

type HeaderEntry = { source: string; headers: Array<{ key: string; value: string }> };
type VercelConfig = { regions?: string[]; headers?: HeaderEntry[] };

/** The baseline every response carries. */
const BASELINE: Record<string, string> = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
  "Strict-Transport-Security": "max-age=31536000",
};

test("vercel.json exists and parses", () => {
  const raw = readFileSync(vercelJsonPath, "utf8");
  assert.doesNotThrow(() => JSON.parse(raw) as VercelConfig);
});

test("every function is pinned to fra1 (Frankfurt)", () => {
  const config = JSON.parse(readFileSync(vercelJsonPath, "utf8")) as VercelConfig;
  assert.ok(Array.isArray(config.regions), "regions is missing from vercel.json — functions would run in iad1 (USA)");
  assert.deepEqual(
    config.regions,
    ["fra1"],
    `regions must be exactly ["fra1"] (Frankfurt); found ${JSON.stringify(config.regions)}`,
  );
  // No per-function override may escape Europe either.
  const functions = (config as { functions?: Record<string, { regions?: string[] }> }).functions ?? {};
  for (const [name, def] of Object.entries(functions)) {
    assert.deepEqual(
      def.regions,
      ["fra1"],
      `function ${name} overrides the region: ${JSON.stringify(def.regions)}`,
    );
  }
});

test("the baseline security headers are set for every route", () => {
  const config = JSON.parse(readFileSync(vercelJsonPath, "utf8")) as VercelConfig;
  const catchAll = (config.headers ?? []).find(
    (entry) => entry.source === "/(.*)" || entry.source === "/(.*)/",
  );
  assert.ok(catchAll, 'no headers entry with source "/(.*)" — the baseline would not apply to every route');
  const applied = new Map(catchAll.headers.map((h) => [h.key, h.value]));
  for (const [key, value] of Object.entries(BASELINE)) {
    assert.equal(
      applied.get(key),
      value,
      applied.has(key)
        ? `header ${key} changed value: expected "${value}", found "${applied.get(key)}"`
        : `baseline header ${key} is missing from vercel.json`,
    );
  }
});
