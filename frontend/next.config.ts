import type { NextConfig } from "next";
import { validateApiBaseUrl } from "./src/lib/utils/settings";

/**
 * The application's server-only settings, validated at boot.
 *
 * `PORTAL_API_BASE_URL` is where the server-side API bridge forwards
 * same-origin `/api/*` calls. It is never exposed to the browser: nothing
 * in this project may carry the `NEXT_PUBLIC_` prefix. Failing fast here —
 * at build and boot, not at first request — follows ADR-026: a missing or
 * malformed deployment setting is an error, not a silent default. A
 * production build additionally refuses `http://`, because a production
 * deployment talking plaintext to its backend is a misconfiguration.
 */
const apiBase = validateApiBaseUrl(process.env.PORTAL_API_BASE_URL, {
  production: process.env.NODE_ENV === "production",
});
if (!apiBase.ok) {
  throw new Error(apiBase.reason);
}

const nextConfig: NextConfig = {
  /*
   * No next/font/google: the font stack is the system stack declared in
   * globals.css, so the build needs no network beyond the npm registry.
   */
};

export default nextConfig;
