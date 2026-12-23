/**
 * The invitation page (WO-10): what a link opens.
 *
 * The page's own address holds the invitation token, so the route's
 * metadata refuses every referrer — nothing this page asks for may carry
 * its address onwards — and tells crawlers to keep out: the address is a
 * credential. The gate itself is the client screen's; the page only
 * hands over the token and the server's cookie-presence reading of the
 * request, so a returning client with a live session skips the code.
 */

import type { Metadata } from "next";
import { cookies } from "next/headers";

import { getDictionary } from "@/i18n";
import { hasSessionCookie } from "@/lib/auth/session";
import { InvitationScreen } from "@/components/client/invitation-screen";

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const LOCALE = "en";

/** The route's metadata: no referrer, no indexing — the address is a
 * credential (WO-10 AC-5). */
export const metadata: Metadata = {
  title: getDictionary(LOCALE).invite.metaTitle,
  referrer: "no-referrer",
  robots: { index: false, follow: false },
};

export default async function InviteTokenPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = await params;
  // Cookie presence only — not an access decision. The membership
  // question is the acceptance route's, and the screen asks the preview
  // before anything else either way.
  const cookieStore = await cookies();
  const hasSession = hasSessionCookie(
    cookieStore.getAll().map(({ name, value }) => ({ name, value })),
  );
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-8 px-6 py-16">
      <InvitationScreen token={token} hasSession={hasSession} />
    </main>
  );
}
