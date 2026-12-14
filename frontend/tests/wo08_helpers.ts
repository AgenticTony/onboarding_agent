/**
 * Shared fakes for the WO-08 contract tests.
 *
 * Not a test file: `tests/run.ts` only globs `*.test.ts`, and each criterion's
 * check runs one test file alone, so nothing here may carry state that
 * another file must set up first.
 *
 * Everything the Supabase library says is recorded: the transport is a
 * `fetch` we own, and the cookie store is a map we own. No network, no real
 * project, no real key (ADR-012's rule, restated by the order).
 */

/** An invented project. Nothing ever calls it: every fetch is replaced. */
export const SUPABASE_URL = "https://pytest-project.supabase.co";
export const SUPABASE_KEY = "sb_publishable_pytest_0000000000000000000";
/** The storage key supabase-js derives from the URL's first host label. */
export const STORAGE_KEY = "sb-pytest-project-auth-token";
/** The fixed PKCE verifier key auth-js writes for every flow. */
export const VERIFIER_KEY = `${STORAGE_KEY}-code-verifier`;

/** The signing key id the fake project's JWKS publishes. */
const SIGNING_KID = "11111111-2222-4333-8444-555555555555";

/** One RSA keypair per test process, standing in for the project's signing key. */
let signingKeys: { privateKey: CryptoKey; publicJwk: JsonWebKey } | null = null;

async function keys(): Promise<{ privateKey: CryptoKey; publicJwk: JsonWebKey }> {
  if (signingKeys === null) {
    const pair = await crypto.subtle.generateKey(
      { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
      true,
      ["sign", "verify"],
    );
    const jwk = await crypto.subtle.exportKey("jwk", pair.publicKey);
    const publicJwk: JsonWebKey & { kid: string; alg: string; use: string } = { ...jwk, kid: SIGNING_KID, alg: "RS256", use: "sig" };
    signingKeys = { privateKey: pair.privateKey, publicJwk };
  }
  return signingKeys as { privateKey: CryptoKey; publicJwk: JsonWebKey };
}

/** The JWKS document the fake project serves. */
export async function jwksBody(): Promise<{ keys: JsonWebKey[] }> {
  return { keys: [(await keys()).publicJwk] };
}

/** A JSON response carrying the JWKS. */
export async function jwksResponse(): Promise<Response> {
  return jsonResponse(200, await jwksBody());
}

function base64url(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString("base64url");
}

/**
 * A real RS256 access token, signed with the fake project's key, carrying
 * the claims `getClaims` validates (`exp` above all).
 */
export async function signedAccessToken(claims: { sub?: string; expiresIn?: number; padding?: number; kid?: string } = {}): Promise<string> {
  const { privateKey } = await keys();
  const header = base64url(new TextEncoder().encode(JSON.stringify({ alg: "RS256", typ: "JWT", kid: claims.kid ?? SIGNING_KID })));
  const payload = base64url(
    new TextEncoder().encode(
      JSON.stringify({
        iss: `${SUPABASE_URL}/auth/v1`,
        sub: claims.sub ?? "11111111-1111-4111-8111-111111111111",
        aud: "authenticated",
        role: "authenticated",
        iat: Math.floor(Date.now() / 1000),
        exp: Math.floor(Date.now() / 1000) + (claims.expiresIn ?? 3600),
        session_id: "99999999-9999-4999-8999-999999999999",
        ...(claims.padding !== undefined ? { padding: "p".repeat(claims.padding) } : {}),
      }),
    ),
  );
  const signature = await crypto.subtle.sign(
    "RSASSA-PKCS1-v1_5",
    privateKey,
    new TextEncoder().encode(`${header}.${payload}`),
  );
  return `${header}.${payload}.${base64url(new Uint8Array(signature))}`;
}

/**
 * Serve the fake project's JWKS from a responder, delegating everything
 * else to it. Every test whose sessions must verify wraps its transport's
 * responder in this.
 */
export function withJwks(
  respond: (url: URL, init: RequestInit) => Promise<Response> | Response | Record<string, unknown>,
): (url: URL, init: RequestInit) => Promise<Response> {
  return async (url: URL, init: RequestInit): Promise<Response> => {
    if (url.pathname === "/auth/v1/.well-known/jwks.json") return jwksResponse();
    const answer = await respond(url, init);
    return answer instanceof Response ? answer : jsonResponse(200, answer);
  };
}

/** One cookie write as the library hands it to `setAll`. */
export interface CookieWrite {
  name: string;
  value: string;
  options?: Record<string, unknown>;
}

/**
 * A cookie store with a memory jar and a tape of every `setAll` call.
 *
 * Removals (`maxAge: 0`, or an empty value) delete from the jar, the way a
 * browser honours `Max-Age=0`, so replays of the jar state behave like a
 * browser's cookie jar.
 */
export function makeCookieStore(initial: Record<string, string> = {}) {
  const jar = new Map<string, string>(Object.entries(initial));
  const writes: CookieWrite[][] = [];
  const adapter = {
    getAll: (): Array<{ name: string; value: string }> =>
      [...jar].map(([name, value]) => ({ name, value })),
    setAll: (cookies: CookieWrite[]): void => {
      writes.push(cookies);
      for (const cookie of cookies) {
        const maxAge = (cookie.options as { maxAge?: number } | undefined)?.maxAge;
        if (maxAge === 0 || cookie.value === "") jar.delete(cookie.name);
        else jar.set(cookie.name, cookie.value);
      }
    },
  };
  return { jar, writes, adapter };
}

/** Encode a value the way `@supabase/ssr` writes cookies (base64url JSON). */
export function base64urlJson(value: unknown): string {
  return `base64-${Buffer.from(JSON.stringify(value), "utf8").toString("base64url")}`;
}

/** Decode a stored cookie value back to readable text ("" when not encoded). */
export function decodeStored(value: string): string {
  if (!value.startsWith("base64-")) return value;
  return Buffer.from(value.slice("base64-".length), "base64url").toString("utf8");
}

/** The session cookie's stored value, chunks joined ("" when absent). */
export function storedSession(jar: Map<string, string>, storageKey: string): string {
  const direct = jar.get(storageKey);
  if (direct !== undefined) return decodeStored(direct);
  const chunks = [...jar]
    .filter(([name]) => name.startsWith(`${storageKey}.`))
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([, value]) => value);
  return chunks.map(decodeStored).join("");
}

/** An invented user in the shape auth-js expects from the Auth server. */
export function userJson(): Record<string, unknown> {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    aud: "authenticated",
    role: "authenticated",
    email: "owner@example.test",
    app_metadata: { provider: "email", providers: ["email"] },
    user_metadata: {},
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

/** A session body in the shape `_sessionResponse` transforms. */
export function sessionJson(overrides: {
  accessToken?: string;
  refreshToken?: string;
  expiresIn?: number;
} = {}): Record<string, unknown> {
  const expiresIn = overrides.expiresIn ?? 3600;
  return {
    access_token: overrides.accessToken ?? "access-token-1",
    token_type: "bearer",
    expires_in: expiresIn,
    expires_at: Math.floor(Date.now() / 1000) + expiresIn,
    refresh_token: overrides.refreshToken ?? "refresh-token-1",
    user: userJson(),
  };
}

/** Plant a whole session cookie (unexpired by default) into a store. */
export function plantSession(
  store: ReturnType<typeof makeCookieStore>,
  overrides: { accessToken?: string; refreshToken?: string; expiresIn?: number } = {},
): void {
  store.jar.set(STORAGE_KEY, base64urlJson(sessionJson(overrides)));
}

/**
 * Plant a session whose access token is a real, correctly signed JWT —
 * what every flow that verifies through `getClaims` needs.
 *
 * @returns The planted access token.
 */
export async function plantVerifiedSession(
  store: ReturnType<typeof makeCookieStore>,
  overrides: { refreshToken?: string; expiresIn?: number } = {},
): Promise<string> {
  const accessToken = await signedAccessToken({ expiresIn: overrides.expiresIn });
  plantSession(store, { accessToken, refreshToken: overrides.refreshToken, expiresIn: overrides.expiresIn });
  return accessToken;
}

/** A legacy anon key: JWT-shaped, role claim "anon" (structure only — nothing checks its signature). */
export function legacyAnonKey(): string {
  const encode = (value: unknown): string => Buffer.from(JSON.stringify(value), "utf8").toString("base64url");
  return `${encode({ alg: "HS256", typ: "JWT" })}.${encode({ role: "anon", iat: 1700000000, exp: 1900000000 })}.not-a-real-signature`;
}

/** A service-role key: JWT-shaped, role claim "service_role". */
export function serviceRoleKey(): string {
  const encode = (value: unknown): string => Buffer.from(JSON.stringify(value), "utf8").toString("base64url");
  return `${encode({ alg: "HS256", typ: "JWT" })}.${encode({ role: "service_role", iat: 1700000000, exp: 1900000000 })}.not-a-real-signature`;
}

/** One recorded outbound call. */
export interface FetchCall {
  url: string;
  init: RequestInit;
}

/** The calls a test cares about: everything except the one-time key-set fetch. */
export function backendCalls(transport: { calls: FetchCall[] }): FetchCall[] {
  return transport.calls.filter((call) => !call.url.includes("/.well-known/jwks.json"));
}

/**
 * A `fetch` replacement that records every call and answers from a handler.
 *
 * The handler receives the parsed URL (absolute) and the init; it returns a
 * `Response`, a plain body object (JSON-encoded 200), or throws to simulate
 * a network failure.
 */
export function recordedFetch(
  respond: (url: URL, init: RequestInit) => Promise<Response> | Response | Record<string, unknown>,
) {
  const calls: FetchCall[] = [];
  const impl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    // Same-origin relative paths (what apiFetch sends) resolve against an
    // invented origin; absolute URLs pass through unchanged.
    const url = new URL(String(input), "https://app.test");
    const mergedInit = init ?? {};
    calls.push({ url: url.toString(), init: mergedInit });
    const answer = await respond(url, mergedInit);
    if (answer instanceof Response) return answer;
    return new Response(JSON.stringify(answer), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  return { calls, fetch: impl as unknown as typeof fetch };
}

/** A JSON `Response`, the way the provider and the backend answer. */
export function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

/** Answer a Supabase auth endpoint call: exchange, refresh, user, logout. */
export function supabaseAuthHandler(
  routes: Partial<Record<"exchange" | "refresh" | "user" | "logout" | "otp", () => Response>>,
): (url: URL, init: RequestInit) => Response {
  return (url: URL, init: RequestInit): Response => {
    const path = url.pathname;
    const grant = url.searchParams.get("grant_type");
    if (path === "/auth/v1/token" && grant === "pkce") {
      const answer = routes.exchange?.();
      if (answer) return answer;
    }
    if (path === "/auth/v1/token" && grant === "refresh_token") {
      const answer = routes.refresh?.();
      if (answer) return answer;
    }
    if (path === "/auth/v1/user" && init.method === "GET") {
      const answer = routes.user?.();
      if (answer) return answer;
    }
    if (path === "/auth/v1/logout") {
      const answer = routes.logout?.();
      if (answer) return answer;
    }
    if (path === "/auth/v1/otp" && init.method === "POST") {
      const answer = routes.otp?.();
      if (answer) return answer;
    }
    throw new Error(`unexpected Supabase call in test: ${init.method ?? "GET"} ${path}`);
  };
}

/** Set the server-only Supabase settings every WO-08 test needs. */
export function setSupabaseEnv(): void {
  process.env.PORTAL_SUPABASE_URL = SUPABASE_URL;
  process.env.PORTAL_SUPABASE_PUBLISHABLE_KEY = SUPABASE_KEY;
}

/** Silence the library's console chatter for the duration of one block. */
export function quietConsole(): () => void {
  const original = { warn: console.warn, error: console.error, log: console.log };
  console.warn = () => undefined;
  console.error = () => undefined;
  console.log = () => undefined;
  return () => {
    console.warn = original.warn;
    console.error = original.error;
    console.log = original.log;
  };
}
