/**
 * The sign-in page: internal users request a magic link.
 *
 * The page itself is a server component for copy and metadata; the form is
 * the one client component, which validates with the same schema the
 * server route enforces.
 */

import type { Metadata } from "next";

import { getDictionary } from "@/i18n";
import { SignInForm } from "@/components/shell/sign-in-form";

export const metadata: Metadata = {
  title: getDictionary("en").login.metaTitle,
};

export default function LoginPage() {
  const t = getDictionary("en").login;
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-8 px-6 py-16">
      <div>
        <h1 className="text-display text-ink">{t.title}</h1>
        <p className="mt-2 text-ink-muted">{t.intro}</p>
      </div>
      <SignInForm />
    </main>
  );
}
