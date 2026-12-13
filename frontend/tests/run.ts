/**
 * The suite runner behind `npm test`.
 *
 * Runs Node's built-in test runner over every `.test.ts` and `.test.tsx`
 * file under `tests/` (tsx is the loader, so component tests import real
 * modules and path aliases). Two properties the bare CLI does not give
 * us:
 *
 *   - a `.test.tsx` file is run just like a `.test.ts` one — a suite
 *     written with JSX must not be silently skipped;
 *   - a run that executes zero tests fails. A glob typo or an empty
 *     tests directory must never look green.
 */
import { run } from "node:test";
import { spec } from "node:test/reporters";
import process from "node:process";

const globPatterns = ["tests/**/*.test.ts", "tests/**/*.test.tsx"];

const stream = run({ globPatterns });

let passed = 0;
let failed = 0;
stream.on("test:pass", () => {
  passed += 1;
});
stream.on("test:fail", () => {
  failed += 1;
});

stream.pipe(spec()).pipe(process.stdout);

stream.once("close", () => {
  const total = passed + failed;
  if (total === 0) {
    console.error(`test runner: no tests were run (patterns: ${globPatterns.join(", ")})`);
    process.exit(1);
  }
  console.error(`test runner: ${passed} passed, ${failed} failed`);
  process.exit(failed > 0 ? 1 : 0);
});
