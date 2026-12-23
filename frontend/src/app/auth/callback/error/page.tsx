/**
 * The dead-code landing page: copy, a way out, no loop.
 *
 * Reaching this page without a `reason` means the code was missing, used
 * or expired — the verifier is gone and only a fresh sign-in helps. With
 * `?reason=unavailable` the provider — not the link — is the problem: the
 * verifier cookie still exists, and opening the same link again in a
 * moment is exactly the right thing to do.
 *
 * WO-10 adds the client's landing: with `?flow=invitation` the visitor
 * is a client, and when their browser still holds the pending
 * invitation, the way back is their own invitation link — not the
 * internal sign-in page a client has no address for. A client with no
 * pending invitation is offered the page's copy and a way out to the
 * invitation entry, which says where the link comes from.
 */

import Link from "next/link";
import { cookies } from "next/headers";

import { getDictionary } from "@/i18n";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { INVITATION_FLOW, isInvitationToken, readPendingInvitation } from "@/lib/auth/pending-invitation";

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const LOGIN_PATH = "/login";
const INVITE_PATH = "/invite";

/** The copy and the way out for one landing reason. */
export interface CallbackErrorCopy {
  title: string;
  body: string;
  action: string;
  /** Where the action goes; null when there is nowhere honest to go. */
  actionHref: string | null;
}

/**
 * The presentational page: copy chosen by the caller, testable directly.
 */
export function CallbackErrorView({
  title,
  body,
  action,
  actionHref,
}: {
  title: string;
  body: string;
  action: string;
  actionHref: string | null;
}): React.ReactElement {
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-8 px-6 py-16">
      <Card>
        <CardHeader>
          <CardTitle>
            <h1>{title}</h1>
          </CardTitle>
          <CardDescription>{body}</CardDescription>
        </CardHeader>
        <CardContent>
          <Button asChild>
            <Link href={actionHref ?? INVITE_PATH}>{action}</Link>
          </Button>
        </CardContent>
      </Card>
    </main>
  );
}

/**
 * Copy for one landing reason and one visitor.
 *
 * @param reason - The query's reason, or nothing for the dead-code copy.
 * @param flow - The query's flow marker: the invitation flow selects the
 *   client's copy.
 * @param pendingToken - The pending invitation token, when the caller
 *   read one from the cookies; anything that is not a token's shape is
 *   no way back.
 * @returns The title, body, action and where the action goes.
 */
export function callbackErrorCopy(
  reason: string | undefined,
  flow?: string | null,
  pendingToken?: string | null,
): CallbackErrorCopy {
  const t = getDictionary("en").auth;
  if (flow === INVITATION_FLOW) {
    // A way back only for a value that is exactly a token's shape: a
    // cookie is untrusted input, and a tossed value is no invitation.
    const wayBack =
      typeof pendingToken === "string" && isInvitationToken(pendingToken)
        ? `/invite/${pendingToken}`
        : null;
    if (reason === "unavailable") {
      return {
        title: t.callbackClientUnavailableTitle,
        body: t.callbackClientUnavailableBody,
        action: t.callbackClientAction,
        actionHref: wayBack,
      };
    }
    return {
      title: t.callbackClientErrorTitle,
      body: t.callbackClientErrorBody,
      action: t.callbackClientAction,
      actionHref: wayBack,
    };
  }
  if (reason === "unavailable") {
    return { title: t.callbackUnavailableTitle, body: t.callbackUnavailableBody, action: t.callbackUnavailableAction, actionHref: LOGIN_PATH };
  }
  return { title: t.callbackErrorTitle, body: t.callbackErrorBody, action: t.callbackErrorAction, actionHref: LOGIN_PATH };
}

export default async function CallbackErrorPage({
  searchParams,
}: {
  searchParams: Promise<{ reason?: string; flow?: string }>;
}) {
  const { reason, flow } = await searchParams;
  const cookieStore = await cookies();
  const pending =
    flow === INVITATION_FLOW
      ? readPendingInvitation(cookieStore.getAll().map(({ name, value }) => ({ name, value })))
      : null;
  const copy = callbackErrorCopy(reason, flow, pending);
  return (
    <CallbackErrorView
      title={copy.title}
      body={copy.body}
      action={copy.action}
      actionHref={copy.actionHref}
    />
  );
}
