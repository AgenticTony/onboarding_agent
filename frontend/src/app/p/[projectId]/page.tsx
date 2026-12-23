/**
 * The onboarding landing's page (WO-10 AC-4): `/p/{projectId}`, what a
 * client sees after acceptance.
 *
 * The shell's layout has already gated the session; this page asks the
 * server for the one project it was named for, and a project the caller
 * cannot see — foreign, missing, or an id that is not one — is the
 * framework's not-found, never a landing. A service that could not be
 * asked is not "not found": it is the shell's cannot-reach state.
 */

import type { Metadata } from "next";
import { cookies } from "next/headers";
import { notFound, redirect } from "next/navigation";

import { getDictionary } from "@/i18n";
import { CLIENT_SIGN_IN_PATH } from "@/lib/auth/client-sign-in-path";
import { readOnlyCookieAdapter } from "@/lib/supabase/next-adapters";
import { fetchLandingProject } from "@/lib/api/landing";
import { ServiceUnreachable } from "@/components/shell/service-unreachable";
import { OnboardingLanding } from "@/components/client/onboarding-landing";

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const LOCALE = "en";

export const metadata: Metadata = {
  title: getDictionary(LOCALE).landing.metaTitle,
};

export default async function ProjectLandingPage({
  params,
}: {
  params: Promise<{ projectId: string }>;
}) {
  const { projectId } = await params;
  const cookieStore = await cookies();
  const adapter = readOnlyCookieAdapter(
    () => cookieStore.getAll().map(({ name, value }) => ({ name, value })),
  );
  const result = await fetchLandingProject(adapter, { projectId });
  if (!result.ok) {
    if (result.reason === "no-session") redirect(CLIENT_SIGN_IN_PATH);
    if (result.reason === "unreachable") return <ServiceUnreachable />;
    // Foreign, missing or not an id: none of these is a project to land
    // on, and the not-found page says nothing about which it was.
    notFound();
  }
  return (
    <OnboardingLanding projectTitle={result.project.title} />
  );
}
