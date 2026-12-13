# Frontend — AI Client Discovery Portal

Next.js App Router application, TypeScript strict, Tailwind CSS v4 with
design tokens, thin primitives, typed i18n and Node's built-in test runner.
Built by WO-03 (see `BUILD-ORDER.md`); every later screen builds on this shell.

## Commands

Run from `frontend/`:

```bash
npm run dev       # develop (needs .env.local, see below)
npm run lint      # ESLint (eslint-config-next, flat config)
npm run typecheck # next typegen + tsc --noEmit (no env var needed)
npm test          # node:test with tsx as the loader (tests/**/*.test.{ts,tsx})
npm run build     # production build (needs PORTAL_API_BASE_URL)
```

`dev` and `build` read `PORTAL_API_BASE_URL` and fail without it (fail
early, ADR-026). `typecheck` substitutes a placeholder when the variable
is unset — a type-check serves no request — and `lint`/`test` never read
it.

## Environment

`frontend/.env.example` lists every variable the application reads:
`PORTAL_API_BASE_URL`, the backend the server-side API bridge will call
(from WO-08). It is server-only — nothing in this project may carry the
`NEXT_PUBLIC_` prefix. The build fails without it (fail early, ADR-026).

## Layout

- `src/app/` — root layout and the placeholder home page.
- `src/components/ui/` — Button, Input, Label, Card, Alert; token-only,
  built on `class-variance-authority`, `cn()` and Radix primitives from
  the `radix-ui` package.
- `src/i18n/` — one dictionary file per screen under `en/`, composed by
  `index.ts`; `useT()` for client components, `getDictionary()` for the
  server, `interpolate()` for `{name}` placeholders. A test fails on
  hard-coded English outside the dictionaries.
- `src/lib/utils/cn.ts` — the class-name helper (clsx + tailwind-merge).
- `tests/` — Node tests; `tests/wo03_i18n.ts` holds the scanner used by
  `tests/wo03_i18n.test.ts`.

## Deployment

`frontend/vercel.json` pins every function to `fra1` (Frankfurt) and sets
the baseline security headers; `tests/wo03_vercel.test.ts` fails if either
drifts. Vercel's default region is `iad1` (USA). Vercel reads the file
from the project's Root Directory, which for this repository is
`frontend/`.
