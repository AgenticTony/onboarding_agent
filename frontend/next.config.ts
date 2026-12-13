import type { NextConfig } from "next";

/**
 * The application's one server-only setting.
 *
 * `PORTAL_API_BASE_URL` is where the server-side API bridge will forward
 * same-origin `/api/*` calls (WO-08). It is never exposed to the browser:
 * nothing in this project may carry the `NEXT_PUBLIC_` prefix. Failing
 * fast here — at build and boot, not at first request — follows ADR-026:
 * a missing deployment setting is an error, not a silent default.
 */
if (!process.env.PORTAL_API_BASE_URL) {
  throw new Error(
    "PORTAL_API_BASE_URL is not set. Copy frontend/.env.example to frontend/.env.local and set it. " +
      "It is server-only: the backend address is never exposed to the browser.",
  );
}

const nextConfig: NextConfig = {
  /*
   * No next/font/google: the font stack is the system stack declared in
   * globals.css, so the build needs no network beyond the npm registry.
   */
};

export default nextConfig;
