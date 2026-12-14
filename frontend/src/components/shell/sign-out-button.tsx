"use client";

/**
 * The sign-out control: POSTs to the server route through the one helper.
 *
 * On success it navigates to the sign-in page. On failure it stays on the
 * page and says so — the session cookie may still be alive, and a user
 * who believes they are signed out when they are not is worse than an
 * error message. The cookie itself is cleared by the route, not by this
 * script: there is nothing to clear here.
 */

import { useState } from "react";
import { useRouter } from "next/navigation";

import { useT } from "@/i18n/useT";
import { apiFetch } from "@/lib/api/apiFetch";
import { apiErrorMessage, ApiError, type ApiCopyKey } from "@/lib/api/errors";
import { Button } from "@/components/ui/button";

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const SIGN_OUT_ROUTE = "/auth/sign-out";
/** The internal sign-in page: both shells are internal-facing today, and
 * WO-10 carries the client's case when it changes that. */
const AFTER_SIGN_OUT = "/login";

/** The logic, testable without the Next router. */
export function SignOutControl({
  navigate,
  fetchImpl,
}: {
  navigate: () => void;
  fetchImpl?: typeof globalThis.fetch;
}) {
  const t = useT().shell;
  const errorCopy = useT().apiErrors;
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const signOut = (): void => {
    setBusy(true);
    setFailure(null);
    apiFetch(SIGN_OUT_ROUTE, { method: "POST" }, { fetch: fetchImpl })
      .then(() => navigate())
      .catch((error: unknown) => {
        // The mapped message, with the request id when there is one; on
        // failure the user stays, and the cookie may still be alive.
        const shown = error instanceof ApiError
          ? apiErrorMessage(errorCopy as Record<ApiCopyKey, string>, error)
          : errorCopy.offline;
        setFailure(shown);
      })
      .finally(() => setBusy(false));
  };
  return (
    <div className="flex flex-col items-end gap-2">
      {failure !== null ? <p className="max-w-xs text-right text-sm text-danger" role="alert">{failure}</p> : null}
      <Button variant="outline" onClick={signOut} disabled={busy}>
        {t.signOut}
      </Button>
    </div>
  );
}

/** The button as the shells render it, wired to the Next router. */
export function SignOutButton({ fetchImpl }: { fetchImpl?: typeof globalThis.fetch }) {
  const router = useRouter();
  return <SignOutControl navigate={() => router.push(AFTER_SIGN_OUT)} fetchImpl={fetchImpl} />;
}
