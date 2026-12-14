"use client";

/**
 * The admin shell's error boundary: copy, and a way to try again. Nothing
 * about the error's content is rendered — no stack, no message.
 */

import { useT } from "@/i18n/useT";
import { Button } from "@/components/ui/button";

export function AdminError({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  const t = useT().shell;
  return (
    <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col items-start gap-4 px-6 py-16">
      <p className="text-ink" role="alert">
        {t.error}
      </p>
      <Button variant="outline" onClick={reset}>
        {t.errorRetry}
      </Button>
    </main>
  );
}

export default AdminError;
