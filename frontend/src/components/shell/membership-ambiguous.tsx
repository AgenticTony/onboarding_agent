/**
 * The ambiguous-membership page: an active member whose memberships do
 * not name exactly one organisation (the backend's 403 `forbidden`). It
 * never claims the account holds no membership — that is `not_a_member`'s
 * page, and confusing the two is the defect this split exists to prevent.
 */

import { getDictionary } from "@/i18n";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { SignOutButton } from "./sign-out-button";

export function MembershipAmbiguousView() {
  const t = getDictionary("en").shell;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.forbiddenTitle}</CardTitle>
        <CardDescription>{t.forbiddenBody}</CardDescription>
      </CardHeader>
      <CardContent />
    </Card>
  );
}

/** The page as the shells render it: the copy, and a way out. */
export function MembershipAmbiguous() {
  return (
    <div className="mx-auto w-full max-w-2xl px-6 py-16">
      <MembershipAmbiguousView />
      <div className="mt-4 flex justify-end">
        <SignOutButton />
      </div>
    </div>
  );
}
