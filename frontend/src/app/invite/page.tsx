/**
 * The invitation entry (WO-10): where a client without a session is
 * sent — a page that says an invitation link is needed, with a contact
 * hint, and no form of any kind.
 *
 * The client shell redirects here (`CLIENT_SIGN_IN_PATH`); the page's
 * own metadata carries the same no-referrer policy as the invitation
 * route beside it.
 */

import type { Metadata } from "next";

import { getDictionary } from "@/i18n";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const LOCALE = "en";

/** The route's metadata: the same no-referrer policy as the invitation
 * route beside it (WO-10 AC-5). */
export const metadata: Metadata = {
  title: getDictionary(LOCALE).invite.metaTitle,
  referrer: "no-referrer",
  robots: { index: false, follow: false },
};

export default function InviteEntryPage() {
  const t = getDictionary(LOCALE).invite;
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-8 px-6 py-16">
      <Card>
        <CardHeader>
          <CardTitle>
            <h1>{t.noLinkTitle}</h1>
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2 text-sm text-ink-muted">
          <p className="break-words">{t.noLinkBody}</p>
          <p className="break-words">{t.contactUnknownHint}</p>
        </CardContent>
      </Card>
    </main>
  );
}
