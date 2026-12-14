/**
 * The gated shell renderer: the server component the layouts render under
 * a Suspense boundary, so the loading state shows while the gate asks.
 *
 * The decision — redirect, no-access, ambiguous membership, wrong shell,
 * cannot-reach, member — is made here, before any component reaches the
 * browser, so a curious user cannot even see the shape of screens they
 * must not use. A 403 is split by its code: `not_a_member` is the
 * no-access page; any other 403 is an active member the portal cannot
 * place, and is told that — never that they hold no membership.
 */

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";

import { gateShell, type ShellAudience } from "@/lib/auth/shell-gate";
import { readOnlyCookieAdapter } from "@/lib/supabase/next-adapters";
import { NoAccess } from "./no-access";
import { MembershipAmbiguous } from "./membership-ambiguous";
import { ServiceUnreachable } from "./service-unreachable";
import { WrongShell } from "./wrong-shell";
import { SignOutButton } from "./sign-out-button";

/** Audience tokens, kept out of the JSX so they stay code and not copy. */
const ADMIN = "admin";
const CLIENT = "client";

/**
 * Render the gated shell for one side of the portal.
 *
 * @param props - `audience` is the membership kind this shell admits;
 *   `shell` picks the wrong-shell copy; `signInPath` is where a visitor
 *   without a session goes; `title` heads the chrome; the children render
 *   for members.
 * @returns The decision's page, or the shell with the children.
 */
export async function GatedShell(props: {
  audience: ShellAudience;
  shell: "admin" | "client";
  signInPath: string;
  title: string;
  children: ReactNode;
}) {
  const cookieStore = await cookies();
  const adapter = readOnlyCookieAdapter(() =>
    cookieStore.getAll().map(({ name, value }) => ({ name, value })),
  );
  const decision = await gateShell(adapter, { audience: props.audience, signInPath: props.signInPath });

  if (decision.kind === "redirect") redirect(decision.to);
  if (decision.kind === "no-access") return <NoAccess />;
  if (decision.kind === "forbidden") return <MembershipAmbiguous />;
  if (decision.kind === "wrong-shell") return <WrongShell audience={props.shell === ADMIN ? ADMIN : CLIENT} />;
  if (decision.kind === "unreachable") return <ServiceUnreachable />;

  return (
    <div className="flex min-h-full flex-col">
      <header className="flex items-center justify-between border-b border-line px-6 py-4">
        <span className="text-sm font-medium text-ink">{props.title}</span>
        <SignOutButton />
      </header>
      <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col px-6 py-10">{props.children}</main>
    </div>
  );
}
