# Frontend — AI Client Discovery Portal

Next.js App Router application, TypeScript strict, Tailwind CSS v4 with
design tokens, thin primitives, typed i18n and Node's built-in test runner.
Built by WO-03; WO-08 added the authentication session, the server-side
API bridge and the gated app shells. Every later screen builds on these.

## Commands

Run from `frontend/`:

```bash
npm run dev       # develop (needs .env.local, see below)
npm run lint      # ESLint (eslint-config-next, flat config)
npm run typecheck # next typegen + tsc --noEmit (no env var needed)
npm test          # node:test with tsx as the loader (tests/**/*.test.{ts,tsx})
npm run build     # production build (needs PORTAL_API_BASE_URL, https in production)
```

`dev` and `build` read `PORTAL_API_BASE_URL` and fail without it (fail
early, ADR-026); a production build also refuses an `http://` value. The
build validates it fully: an absolute URL, scheme and host only — a path,
query, fragment or missing scheme fails the build, naming the setting.
`typecheck` substitutes a placeholder when the variable is unset — a
type-check serves no request — and `lint`/`test` never read it.

## Environment

`frontend/.env.example` lists every variable the application reads. All
are server-only — nothing in this project may carry the `NEXT_PUBLIC_`
prefix. `frontend/tests/scan-client-bundle.ts` guards the client build:
CI runs it after the build with a canary value for every server-only
setting, and it fails, naming the file, when `.next/static` holds the
value of any `PORTAL_*` variable that is set, the bridge's two header
names (`X-Portal-Client-Address`, `X-Portal-Bridge-Secret`), `@supabase/`
or `supabase.co` — or when there is no build output to scan.

| Setting | What it changes |
|---|---|
| `PORTAL_API_BASE_URL` | The backend the API bridge forwards same-origin `/api` calls to. A bare origin (scheme and host, nothing else); `http://` is allowed only outside production. |
| `PORTAL_SUPABASE_URL` | The Supabase project URL. Read by the one client factory on the server. |
| `PORTAL_SUPABASE_PUBLISHABLE_KEY` | The project's publishable key — never a secret key. |
| `PORTAL_BRIDGE_SECRET` | Optional. The secret shared with the backend: when set, the bridge forwards the client address Vercel vouches for in `X-Portal-Client-Address` and identifies itself with `X-Portal-Bridge-Secret`; when unset, neither header is sent. The address is trusted because Vercel overwrites the forwarding headers itself — on any host that does not, leave it unset. Must match the backend's setting in production. |
| `PORTAL_APP_ORIGIN` | Optional. The origin this app is served from, for the origin check on every state-changing route. On Vercel it falls back to `VERCEL_PROJECT_PRODUCTION_URL` (production) or `VERCEL_URL` (preview) — set it only when several domains serve the app. In local development set it to `http://localhost:3000`, or every sign-in POST is refused (fail closed). |

## How authentication works (ADR-031)

The whole Supabase session — access token and refresh token — lives in
one http-only, `SameSite=Lax`, `Secure` cookie, written through
`@supabase/ssr`'s own cookie options from the one client factory
(`src/lib/supabase/client.ts`; the library's defaults are `httpOnly:
false`, which is why every client passes through it). No Supabase client
runs in the browser: page scripts can read no token, and no value of any
server-only setting reaches the client build.

- **Sign-in** (`/login`): an internal user requests a magic link. The
  form posts to `/api/auth/sign-in`; the route calls the provider with
  `emailRedirectTo` pointing at `/auth/callback` of this origin, and the
  PKCE verifier is written as another http-only cookie. `SameSite=Lax`
  (not `Strict`) is required: the link arrives as a navigation from an
  email, and the verifier cookie must travel with it. Sign-in never
  creates a user (`shouldCreateUser: false`) — internal users exist
  before they are invited to sign in. A provider that *answers* —
  refusal included — gets the same uniform ok, so the response never
  reveals whether an address is known; only an unreachable provider is a
  503, which is equally true for every address.
- **Callback** (`/auth/callback`): exchanges the code for a session and
  redirects to the validated relative `next` path only — control
  characters refused outright, and the redirect URL re-checked to stay on
  the request's origin whatever the validator said. A dead code (missing,
  used, expired) is definitive: `/auth/callback/error` with copy, once,
  and the verifier is gone. A transient failure — the provider
  unreachable, or answering 5xx — is not: the exchange is retried once,
  and if the provider is still failing the verifier cookie survives and
  the landing page says to open the same link again later.
- **Refresh and verify**: `src/proxy.ts` runs before every route (pages
  and the `/api` bridge alike; only static assets are excluded) and
  verifies the access token locally with `getClaims()` — against the
  project's signing keys, which the library caches for the whole process
  — which also refreshes a token that has expired, writing every cookie
  of the refreshed batch (chunks and removals) onto request and response.
  A valid, unexpired session costs the provider nothing after the first
  key-set fetch of the process. A project still signing with a symmetric
  legacy key cannot be verified locally and its tokens are refused before
  the provider is asked — such a project cannot sign in to this portal at
  all until it moves to asymmetric signing keys.
  The session read the bridge and the shells use verifies the same way,
  so a tampered session cookie is no session at all — and an expired
  token is judged from the token itself, before the library is asked,
  because the proxy owns refreshing.
- **Sign-out** (`/api/auth/sign-out`, POST): revokes the session at the
  provider and clears the cookie regardless of the provider's answer.

## The API bridge

Every browser call goes to this origin: `/api/<path>` is forwarded by
`src/app/api/[...path]/route.ts` to `PORTAL_API_BASE_URL` with the
server-held access token attached (`src/lib/api/bridge.ts`). The bridge
is never an open proxy: the path is validated in raw and decoded form,
the path-and-method allowlist in `src/lib/api/bridge-allowlist.ts` fails
closed with 404, the inbound `Host`, `Cookie`, `Authorization` and every
`X-Portal-*` header never cross, and the response body streams through
unchanged (server-sent events included) with a caller's disconnect
cancelling the upstream request. Adding a backend route to the bridge is
one line in the allowlist.

Every state-changing route — the bridge's and the sign-in and sign-out
routes alike — requires the `Origin` header to equal the deployment
origin (OWASP's origin check; `src/lib/api/origin.ts`). The origin comes
from `PORTAL_APP_ORIGIN` or Vercel's own variables, never from the
request's `Host`.

`apiFetch()` (`src/lib/api/apiFetch.ts`) is the one door from the
browser: it prefixes `/api`, sends no request id (the backend generates
its own and ignores inbound ones), reads the response's `X-Request-Id`
onto every typed error, applies a `content-type` default only to string
bodies (a `FormData` keeps its own multipart boundary), and maps the
backend's one error shape
(`{"error": {"code", "message"}, "request_id"}`) to typed errors whose
user-facing messages come from the i18n dictionary. No other file under
`src/` calls `fetch`.

The shells gate on the server inside a Suspense boundary whose fallback
is the loading state, so the loading copy shows while the gate asks. A
403 is split by its code: `not_a_member` is the no-access page; any other
403 is an active member the portal cannot place, told that — never that
they hold no membership.

## Layout

- `src/app/` — root layout, the home page, `/login`, `/auth/callback`,
  the gated `/admin` and `/p` shells (loading and error states beside
  them), `/api/[...path]` (the bridge) and `/api/auth/*` (sign-in,
  sign-out).
- `src/components/shell/` — the sign-in form, the sign-out button, the
  no-access and cannot-reach pages.
- `src/components/ui/` — Button, Input, Label, Card, Alert; token-only,
  built on `class-variance-authority`, `cn()` and Radix primitives from
  the `radix-ui` package.
- `src/i18n/` — one dictionary file per screen under `en/`, composed by
  `index.ts`; `useT()` for client components, `getDictionary()` for the
  server, `interpolate()` for `{name}` placeholders. A test fails on
  hard-coded English outside the dictionaries.
- `src/lib/supabase/` — the client factory (the one place cookie options
  are set) and the Next.js cookie adapters.
- `src/lib/auth/` — the session, the callback, sign-in and sign-out, the
  shells' gate, and the `next` validator.
- `src/lib/api/` — the bridge, its allowlist, the origin check, the one
  error mapping and `apiFetch()`. The only place `fetch` is called.
- `src/proxy.ts` — the session refresh, before every route.
- `tests/` — Node tests; `tests/wo03_i18n.ts` holds the scanner used by
  `tests/wo03_i18n.test.ts`, `tests/wo08_helpers.ts` the shared fakes
  for the WO-08 contract tests.

## Deployment

`frontend/vercel.json` pins every function to `fra1` (Frankfurt) and sets
the baseline security headers; `tests/wo03_vercel.test.ts` fails if either
drifts. Vercel's default region is `iad1` (USA). Vercel reads the file
from the project's Root Directory, which for this repository is
`frontend/`.
