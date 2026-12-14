"use client";

/**
 * The magic-link form.
 *
 * React Hook Form with a Zod schema (both sides of the validation agree:
 * this schema and the server route's). The submit goes through
 * `apiFetch`, the one door to the API, so no fetch lives here and the
 * request carries no token — the session is a cookie the server holds.
 */

import { useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

import { useT } from "@/i18n/useT";
import { apiFetch } from "@/lib/api/apiFetch";
import { apiErrorMessage, ApiError } from "@/lib/api/errors";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";

/** The form's shape: one email. */
const SignInSchema = z.object({
  email: z.string().trim().min(1, { message: "required" }).max(254).pipe(z.email({ message: "invalid" })),
});

type SignInValues = z.infer<typeof SignInSchema>;

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const SIGN_IN_ROUTE = "/auth/sign-in";
const EMAIL_FIELD = "email";

/**
 * The form. Accepts a `fetchImpl` so tests can replace the transport; the
 * prop never reaches production use.
 */
export function SignInForm({ fetchImpl }: { fetchImpl?: typeof globalThis.fetch }) {
  const t = useT().login;
  const errorCopy = useT().apiErrors;
  const [sent, setSent] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<SignInValues>({
    resolver: zodResolver(SignInSchema),
    defaultValues: { email: "" },
  });

  const messageFor = (code: string | undefined): string =>
    code === "required" ? t.emailRequired : t.emailInvalid;

  const submit = handleSubmit(async ({ email }) => {
    setFailure(null);
    try {
      await apiFetch(SIGN_IN_ROUTE, {
        method: "POST",
        body: JSON.stringify({ email }),
      }, { fetch: fetchImpl });
      setSent(true);
    } catch (error) {
      // The message a user sees comes from the dictionary and quotes the
      // request id; the route's answers are uniform, so nothing about the
      // address is revealed by showing it.
      setFailure(error instanceof ApiError ? apiErrorMessage(errorCopy, error) : errorCopy.offline);
    }
  });

  if (sent) {
    return (
      <div className="flex flex-col gap-4">
        <Alert>
          <AlertTitle>{t.sentTitle}</AlertTitle>
          <AlertDescription>{t.sentBody}</AlertDescription>
        </Alert>
        <Button variant="outline" className="w-fit" onClick={() => setSent(false)}>
          {t.sentAnother}
        </Button>
      </div>
    );
  }

  return (
    <form className="flex max-w-md flex-col gap-4" onSubmit={submit} noValidate>
      <div className="flex flex-col gap-2">
        <Label htmlFor="email">{t.emailLabel}</Label>
        <Input
          id="email"
          type="email"
          autoComplete="email"
          inputMode="email"
          placeholder={t.emailPlaceholder}
          {...register(EMAIL_FIELD)}
        />
        {errors.email ? <p className="text-sm text-danger">{messageFor(errors.email.message)}</p> : null}
      </div>
      {failure !== null ? <p className="text-sm text-danger" role="alert">{failure}</p> : null}
      <Button type="submit" disabled={isSubmitting} className="w-fit">
        {isSubmitting ? t.submitting : t.submit}
      </Button>
    </form>
  );
}
