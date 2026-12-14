/**
 * The frontend's server-only settings, read lazily per call.
 *
 * Everything the application owns carries the `PORTAL_` prefix; variables
 * owned by the platform (`VERCEL_*`) keep their names (ADR-026's rule,
 * which is about the application's own namespace). Nothing here may ever
 * be exposed to the browser: no `NEXT_PUBLIC_` exists in this project, and
 * these functions are imported only by server code.
 *
 * The backend's equivalent lives in its one `Settings` class; the frontend
 * has no boot-time container, so `next.config.ts` validates what it can at
 * build time (AC: `PORTAL_API_BASE_URL`), and the rest fail closed where
 * they are used.
 */

/** The process environment, overridable in tests. */
export type Env = Record<string, string | undefined>;

/** A validated `PORTAL_API_BASE_URL`. */
export interface ValidBaseUrl {
  ok: true;
  url: URL;
}

/** A refusal that names the setting (AC-6 of the boot contract). */
export interface InvalidBaseUrl {
  ok: false;
  reason: string;
}

/**
 * A misconfigured Supabase setting — not a session state.
 *
 * Callers that read sessions must tell this apart from "no session": a
 * signed-in visitor whose deployment is misconfigured is owed a
 * service-unavailable answer, not a redirect to sign-in.
 */
export class SupabaseSettingsError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SupabaseSettingsError"; // i18n-ok: exception class name, never rendered
  }
}

/**
 * Validate a backend base URL: an absolute http(s) URL with a host and
 * nothing else — no path, no query, no fragment — and https in production.
 *
 * @param value - The candidate value of `PORTAL_API_BASE_URL`.
 * @param options - `production` decides whether `http://` is allowed at
 *   all; a production build or boot refuses it.
 * @returns The parsed URL, or a reason that names the setting.
 */
export function validateApiBaseUrl(
  value: string | undefined,
  options: { production: boolean },
): ValidBaseUrl | InvalidBaseUrl {
  const name = "PORTAL_API_BASE_URL";
  if (!value || value.trim() === "") {
    return { ok: false, reason: `${name} is not set. Copy frontend/.env.example to frontend/.env.local and set it. It is server-only.` }; // i18n-ok: boot error for the operator, never rendered to a user
  }
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    return { ok: false, reason: `${name} must be an absolute URL with a scheme and a host; got "${value}".` }; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return { ok: false, reason: `${name} must use https (or http outside production); got "${value}".` }; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (options.production && parsed.protocol === "http:") {
    return { ok: false, reason: `${name} must be https in production; got "${value}".` }; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (!parsed.hostname) {
    return { ok: false, reason: `${name} must name a host; got "${value}".` }; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (parsed.pathname !== "/" || parsed.search || parsed.hash) {
    return { ok: false, reason: `${name} must be a bare origin: scheme and host only, no path, query or fragment; got "${value}".` }; // i18n-ok: boot error for the operator, never rendered to a user
  }
  return { ok: true, url: parsed };
}

/**
 * Read and validate the backend base URL from the environment.
 *
 * @param env - The environment to read; the process environment by default.
 * @returns The origin, with no trailing slash.
 * @throws Error naming `PORTAL_API_BASE_URL` when it is missing or invalid,
 *   so a misconfigured deployment fails at the request that needs it, with
 *   the setting named.
 */
export function apiBaseUrl(env: Env = process.env): string {
  const nodeEnv = env.NODE_ENV ?? process.env.NODE_ENV;
  const result = validateApiBaseUrl(env.PORTAL_API_BASE_URL, {
    production: nodeEnv === "production",
  });
  if (!result.ok) throw new Error(result.reason);
  return result.url.origin;
}

/** The Supabase connection, server-only. */
export interface SupabaseConfig {
  url: string;
  publishableKey: string;
}

/**
 * Read and validate the Supabase project settings.
 *
 * The project URL must be an `https` bare origin — the documentation says
 * HTTPS only — and the key must be the publishable key: `sb_secret_…` is
 * refused outright, and a JWT-shaped key is refused unless its `role`
 * claim is `anon` (a legacy anon key passes; a `service_role` JWT never
 * does). A bad value fails closed, here, where the setting is used.
 *
 * @param env - The environment to read; the process environment by default.
 * @returns The project URL and the publishable key.
 * @throws SupabaseSettingsError naming the setting and what is wrong with
 *   it — a deployment fault, never a session state.
 */
export function supabaseConfig(env: Env = process.env): SupabaseConfig {
  const url = env.PORTAL_SUPABASE_URL ?? "";
  const publishableKey = env.PORTAL_SUPABASE_PUBLISHABLE_KEY ?? "";
  const urlError = validateSupabaseUrl(url);
  if (urlError !== null) throw new SupabaseSettingsError(urlError);
  const keyError = validatePublishableKey(publishableKey);
  if (keyError !== null) throw new SupabaseSettingsError(keyError);
  return { url, publishableKey };
}

/** Validate `PORTAL_SUPABASE_URL`: an https bare origin, or why not. */
function validateSupabaseUrl(value: string | undefined): string | null {
  const name = "PORTAL_SUPABASE_URL";
  if (!value || value.trim() === "") {
    return `${name} is not set. It is the Supabase project URL, server-only.`; // i18n-ok: boot error for the operator, never rendered to a user
  }
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    return `${name} must be an absolute https URL; got "${value}".`; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (parsed.protocol !== "https:") {
    return `${name} must use https; got "${value}".`; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (!parsed.hostname) {
    return `${name} must name a host; got "${value}".`; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (parsed.pathname !== "/" || parsed.search || parsed.hash) {
    return `${name} must be a bare origin: scheme and host only, no path, query or fragment; got "${value}".`; // i18n-ok: boot error for the operator, never rendered to a user
  }
  return null;
}

/** The JWT separator: three dot-separated base64url segments. */
const JWT_SEPARATOR = "."; // i18n-ok: JWT structure token, not copy

/** Validate `PORTAL_SUPABASE_PUBLISHABLE_KEY`: the publishable key only. */
function validatePublishableKey(value: string | undefined): string | null {
  const name = "PORTAL_SUPABASE_PUBLISHABLE_KEY";
  if (!value || value.trim() === "") {
    return `${name} is not set. It is the publishable key, never a secret key; server-only.`; // i18n-ok: boot error for the operator, never rendered to a user
  }
  if (value.startsWith("sb_secret_")) {
    return `${name} must be the publishable key, never a secret key (sb_secret_…).`; // i18n-ok: boot error for the operator, never rendered to a user
  }
  // A legacy anon key is itself a JWT whose role claim is "anon"; any
  // other JWT-shaped key (service_role above all) is a secret.
  const parts = value.split(JWT_SEPARATOR);
  if (parts.length === 3) {
    let role: unknown = undefined;
    try {
      const payload = Buffer.from(parts[1] ?? "", "base64url").toString("utf8");
      role = (JSON.parse(payload) as { role?: unknown }).role;
    } catch {
      role = undefined;
    }
    if (role !== "anon") {
      return `${name} must be the publishable key: a JWT-shaped key whose role is not "anon" is a secret key.`; // i18n-ok: boot error for the operator, never rendered to a user
    }
  }
  return null;
}

/**
 * Read the shared secret the backend and the bridge use to trust the
 * client address.
 *
 * @param env - The environment to read; the process environment by default.
 * @returns The secret, or null when unset: then the bridge sends no address
 *   and no secret header, and the backend rate-limits blind.
 */
export function bridgeSecret(env: Env = process.env): string | null {
  const value = env.PORTAL_BRIDGE_SECRET;
  return value && value.trim() !== "" ? value : null;
}

/**
 * The deployment origin: where this application is actually served.
 *
 * The chain, first match wins:
 *
 * 1. `PORTAL_APP_ORIGIN` — explicit, trusted, server-side. OWASP's
 *    recommended way to know the target origin ("configure your
 *    application to simply know its target origin … the most secure
 *    approach"). Needed whenever several domains serve the app.
 * 2. `VERCEL_PROJECT_PRODUCTION_URL` when `VERCEL_ENV` is `production` —
 *    Vercel sets it on every deployment, preview included, and it names
 *    the production domain a browser is actually visiting.
 * 3. `VERCEL_URL` otherwise — the generated URL of *this* deployment, which
 *    is what a browser visits on a preview.
 *
 * It never comes from the request: `Host` behind a proxy names the proxy's
 * origin, and a forged `Host` must not mint an accepted origin.
 *
 * @param env - The environment to read; the process environment by default.
 * @returns The origin with no trailing slash, or null when nothing
 *   configures it — every origin check then fails closed.
 * @throws Error naming `PORTAL_APP_ORIGIN` when it is set but malformed:
 *   fail closed and log, never a quiet fall-back to the platform
 *   variables that would refuse every POST from the real domain.
 */
export function deploymentOrigin(env: Env = process.env): string | null {
  const explicit = env.PORTAL_APP_ORIGIN;
  if (explicit && explicit.trim() !== "") {
    let parsed: URL;
    try {
      parsed = new URL(explicit);
    } catch {
      throw new Error(`PORTAL_APP_ORIGIN is set but is not a URL: "${explicit}". It must be a bare http(s) origin. Refusing rather than falling back.`); // i18n-ok: operator error log naming the setting, never rendered
    }
    if ((parsed.protocol !== "https:" && parsed.protocol !== "http:") || parsed.pathname !== "/" || parsed.search || parsed.hash) {
      throw new Error(`PORTAL_APP_ORIGIN is set but is not a bare http(s) origin: "${explicit}". Refusing rather than falling back.`); // i18n-ok: operator error log naming the setting, never rendered
    }
    return parsed.origin;
  }
  if (env.VERCEL_ENV === "production" && env.VERCEL_PROJECT_PRODUCTION_URL) {
    return `https://${env.VERCEL_PROJECT_PRODUCTION_URL}`;
  }
  if (env.VERCEL_URL) {
    return `https://${env.VERCEL_URL}`;
  }
  return null;
}
