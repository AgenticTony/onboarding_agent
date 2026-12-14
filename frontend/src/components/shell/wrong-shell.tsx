/**
 * The wrong-shell page: a signed-in member of the other kind. It says
 * which side of the portal this is — never that the member has no
 * membership.
 */

import { getDictionary } from "@/i18n";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { SignOutButton } from "./sign-out-button";

/** Audience tokens, kept out of the JSX so they stay code and not copy. */
const ADMIN = "admin";

/** Which side's copy to show. */
export function WrongShellView({ audience }: { audience: "admin" | "client" }) {
  const t = getDictionary("en").shell;
  const body = audience === ADMIN ? t.wrongShellAdminBody : t.wrongShellClientBody;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.wrongShellTitle}</CardTitle>
        <CardDescription>{body}</CardDescription>
      </CardHeader>
      <CardContent />
    </Card>
  );
}

/** The page as the shells render it: the copy, and a way out. */
export function WrongShell({ audience }: { audience: "admin" | "client" }) {
  return (
    <div className="mx-auto w-full max-w-2xl px-6 py-16">
      <WrongShellView audience={audience} />
      <div className="mt-4 flex justify-end">
        <SignOutButton />
      </div>
    </div>
  );
}
