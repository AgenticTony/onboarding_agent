/**
 * The admin shell layout: the chrome wrapper, kept free of awaits so it
 * renders instantly. The gate runs in `GatedShell`, rendered under a
 * Suspense boundary whose fallback is the loading state — so the loading
 * copy shows while the gate asks, not after it.
 */

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { getDictionary } from "@/i18n";
import { hasSessionCookie } from "@/lib/auth/session";
import { GatedShell } from "@/components/shell/gated-shell";
import { AdminLoading } from "./loading";

/** Route and audience tokens, kept out of the JSX so they stay code and not copy. */
const ORG_AUDIENCE = "org_member";
const ADMIN_SHELL = "admin";
const LOGIN_PATH = "/login";
const LOCALE = "en";

export default async function AdminLayout({ children }: { children: React.ReactNode }) {
  // A visitor with no session cookie at all is redirected before the
  // boundary: the check needs no network and is not an access decision —
  // only the membership question waits for the loading state.
  const cookieStore = await cookies();
  if (!hasSessionCookie(cookieStore.getAll().map(({ name, value }) => ({ name, value })))) {
    redirect(LOGIN_PATH);
  }
  return (
    <Suspense fallback={<AdminLoading />}>
      <GatedShell
        audience={ORG_AUDIENCE}
        shell={ADMIN_SHELL}
        signInPath={LOGIN_PATH}
        title={getDictionary(LOCALE).shell.adminTitle}
      >
        {children}
      </GatedShell>
    </Suspense>
  );
}
