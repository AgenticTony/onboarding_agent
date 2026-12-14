/**
 * The client shell's loading state: the Suspense fallback the layout
 * shows while the gate asks the API who is visiting.
 */

import { getDictionary } from "@/i18n";

export function ClientLoading() {
  const t = getDictionary("en").shell;
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 items-center justify-center px-6 py-16">
      <p className="text-ink-muted" role="status">
        {t.clientLoading}
      </p>
    </main>
  );
}

export default ClientLoading;
