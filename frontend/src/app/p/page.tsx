/**
 * The client shell's entry screen (WO-10): `/p`, with no project named.
 *
 * A client has exactly one project, so this resolves it — the one
 * project their membership lets them see — and redirects there. No
 * project, several, or a service that cannot be asked is not a project
 * to guess: the first two are the framework's not-found, and an
 * unreachable service is the shell's cannot-reach state, never a quiet
 * "no access" for a service that was never asked.
 */

import { cookies } from "next/headers";
import { notFound, redirect } from "next/navigation";

import { CLIENT_SIGN_IN_PATH } from "@/lib/auth/client-sign-in-path";
import { readOnlyCookieAdapter } from "@/lib/supabase/next-adapters";
import { fetchOwnProjectPath } from "@/lib/api/landing";
import { ServiceUnreachable } from "@/components/shell/service-unreachable";

export default async function ClientEntryPage() {
  const cookieStore = await cookies();
  const adapter = readOnlyCookieAdapter(
    () => cookieStore.getAll().map(({ name, value }) => ({ name, value })),
  );
  const result = await fetchOwnProjectPath(adapter, {});
  if (result.ok) {
    redirect(result.path);
  }
  if (result.reason === "no-session") {
    // The cookie-presence gate in the layout let this visitor through,
    // but the server refuses the cookie they carry: the way in is the
    // invitation, again.
    redirect(CLIENT_SIGN_IN_PATH);
  }
  if (result.reason === "unreachable") {
    return <ServiceUnreachable />;
  }
  notFound();
}
