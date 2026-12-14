/**
 * The dead-code landing page: copy, a way out, no loop.
 *
 * Reaching this page without a `reason` means the code was missing, used
 * or expired — the verifier is gone and only a fresh sign-in helps. With
 * `?reason=unavailable` the provider — not the link — is the problem: the
 * verifier cookie still exists, and opening the same link again in a
 * moment is exactly the right thing to do.
 */

import Link from "next/link";

import { getDictionary } from "@/i18n";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

/** Route token, kept out of the JSX so it stays code and not copy. The
 * page's only visitors today are internal users; WO-10 carries the
 * client's case. */
const LOGIN_PATH = "/login";

/** The presentational page: copy chosen by the caller, testable directly. */
export function CallbackErrorView({ title, body, action }: { title: string; body: string; action: string }) {
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-8 px-6 py-16">
      <Card>
        <CardHeader>
          <CardTitle>{title}</CardTitle>
          <CardDescription>{body}</CardDescription>
        </CardHeader>
        <CardContent>
          <Button asChild>
            <Link href={LOGIN_PATH}>{action}</Link>
          </Button>
        </CardContent>
      </Card>
    </main>
  );
}

/** Copy for one landing reason (the default is the dead-code copy). */
export function callbackErrorCopy(reason: string | undefined): { title: string; body: string; action: string } {
  const t = getDictionary("en").auth;
  if (reason === "unavailable") {
    return { title: t.callbackUnavailableTitle, body: t.callbackUnavailableBody, action: t.callbackUnavailableAction };
  }
  return { title: t.callbackErrorTitle, body: t.callbackErrorBody, action: t.callbackErrorAction };
}

export default async function CallbackErrorPage({
  searchParams,
}: {
  searchParams: Promise<{ reason?: string }>;
}) {
  const { reason } = await searchParams;
  const copy = callbackErrorCopy(reason);
  return <CallbackErrorView title={copy.title} body={copy.body} action={copy.action} />;
}
