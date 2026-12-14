/**
 * The client shell layout: the chrome wrapper, kept free of awaits so it
 * renders instantly. The gate runs in `GatedShell`, rendered under a
 * Suspense boundary whose fallback is the loading state. The sign-in
 * target for a visitor without a session is the one constant WO-10
 * replaces with the invitation route.
 */

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { getDictionary } from "@/i18n";
import { hasSessionCookie } from "@/lib/auth/session";
import { GatedShell } from "@/components/shell/gated-shell";
import { CLIENT_SIGN_IN_PATH } from "@/lib/auth/client-sign-in-path";
import { ClientLoading } from "./loading";

/** Audience tokens, kept out of the JSX so they stay code and not copy. */
const PROJECT_AUDIENCE = "project_member";
const CLIENT_SHELL = "client";
const LOCALE = "en";

export default async function ClientLayout({ children }: { children: React.ReactNode }) {
  // Redirected before the boundary: see the admin layout.
  const cookieStore = await cookies();
  if (!hasSessionCookie(cookieStore.getAll().map(({ name, value }) => ({ name, value })))) {
    redirect(CLIENT_SIGN_IN_PATH);
  }
  return (
    <Suspense fallback={<ClientLoading />}>
      <GatedShell
        audience={PROJECT_AUDIENCE}
        shell={CLIENT_SHELL}
        signInPath={CLIENT_SIGN_IN_PATH}
        title={getDictionary(LOCALE).shell.clientTitle}
      >
        {children}
      </GatedShell>
    </Suspense>
  );
}
