/**
 * The no-access page: signed in, and told plainly that membership is the
 * problem. This is not the cannot-reach page, and never stands in for it.
 */

import { getDictionary } from "@/i18n";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { SignOutButton } from "./sign-out-button";

export function NoAccessView() {
  const t = getDictionary("en").shell;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.noAccessTitle}</CardTitle>
        <CardDescription>{t.noAccessBody}</CardDescription>
      </CardHeader>
      <CardContent />
    </Card>
  );
}

/** The page as the shells render it: the copy, and a way out. */
export function NoAccess() {
  return (
    <div className="mx-auto w-full max-w-2xl px-6 py-16">
      <NoAccessView />
      <div className="mt-4 flex justify-end">
        <SignOutButton />
      </div>
    </div>
  );
}
