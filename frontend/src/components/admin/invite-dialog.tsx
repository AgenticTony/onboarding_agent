"use client";

/**
 * The invitation dialog (WO-09 AC-3): an email, a role and an expiry;
 * one API call; the link shown exactly once.
 *
 * The role is presented as fixed data — the backend's closed model
 * refuses a role in the body (the route sets `client` itself), so the
 * dialog never sends one. The creation response's `invitation_url`
 * carries the raw token: it lives in one component state variable and
 * nowhere else — not in storage, not in a URL, not in a log line — and
 * closing the dialog clears it.
 */

import { useState, type ReactElement } from "react";
import { useForm, Controller } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { useT, } from "@/i18n/useT";
import { interpolate } from "@/i18n";
import { apiFetchJson } from "@/lib/api/apiFetch";
import { apiErrorMessage, ApiError } from "@/lib/api/errors";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./select";
import { InvitationCreateSchema, type InvitationCreateValues } from "./schemas";
import { invitationRowOf, DEFAULT_EXPIRY_DAYS, EXPIRY_CHOICES } from "./derivers";
import type { InvitationCreatedRow, InvitationRow } from "./types";

/** Field ids, kept out of the JSX so they stay code and not copy. */
const EMAIL_FIELD = "invite-email";
const EXPIRY_FIELD = "invite-expiry";
const LINK_FIELD = "invite-link";

/**
 * The dialog. Accepts a `fetchImpl` so tests can replace the transport;
 * the prop never reaches production use.
 */
export function InviteDialog(props: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The control that opens the dialog: Radix returns focus to it on close. */
  trigger: ReactElement;
  projectId: string;
  /** A plain row, never the creation response: the type refuses the token. */
  onCreated: (invitation: InvitationRow) => void;
  fetchImpl?: typeof globalThis.fetch;
}) {
  const t = useT().admin;
  const errorCopy = useT().apiErrors;
  const [link, setLink] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    reset,
    control,
    formState: { errors, isSubmitting },
  } = useForm<InvitationCreateValues>({
    resolver: zodResolver(InvitationCreateSchema),
    defaultValues: { email: "", expiry_in_days: DEFAULT_EXPIRY_DAYS },
  });

  /** Close clears the link: the one way the token leaves the page is copying. */
  const close = (open: boolean): void => {
    if (!open) {
      setLink(null);
      setCopied(false);
      setCopyFailed(false);
      setFailure(null);
      reset({ email: "", expiry_in_days: DEFAULT_EXPIRY_DAYS });
    }
    props.onOpenChange(open);
  };

  const submit = handleSubmit(async (values) => {
    setFailure(null);
    try {
      const created = await apiFetchJson<InvitationCreatedRow>(
        `/v1/admin/projects/${props.projectId}/invitations`,
        {
          method: "POST",
          // No role: the backend's closed model refuses one, and the
          // route sets "client" itself.
          body: JSON.stringify({ email: values.email, expiry_in_days: values.expiry_in_days }),
        },
        { fetch: props.fetchImpl },
      );
      setCopied(false);
      setCopyFailed(false);
      setLink(created.invitation_url);
      reset({ email: "", expiry_in_days: DEFAULT_EXPIRY_DAYS });
      // The panel keeps a plain row: the token stays in this dialog's
      // state and dies with it (AC-3).
      props.onCreated(invitationRowOf(created));
    } catch (error) {
      setFailure(error instanceof ApiError ? apiErrorMessage(errorCopy, error) : errorCopy.offline);
    }
  });

  const copyLink = async (): Promise<void> => {
    if (link === null) return;
    // "Copied" is said only when the write resolved. A clipboard that
    // does not exist or refuses must say so: a person who closes the
    // dialog believing the one-time link is copied has lost it.
    try {
      if (navigator.clipboard === undefined) throw new Error("no clipboard in this browser"); // i18n-ok: developer-facing guard, never rendered
      await navigator.clipboard.writeText(link);
      setCopied(true);
      setCopyFailed(false);
    } catch {
      setCopied(false);
      setCopyFailed(true);
    }
  };

  return (
    <Dialog open={props.open} onOpenChange={close}>
      <DialogTrigger asChild>{props.trigger}</DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t.inviteDialogTitle}</DialogTitle>
          <DialogDescription>{t.inviteDialogDescription}</DialogDescription>
        </DialogHeader>
        {link !== null ? (
          <div className="flex flex-col gap-4">
            <Alert>
              <AlertTitle>{t.linkWarning}</AlertTitle>
              <AlertDescription>
                <div className="mt-2 flex flex-col gap-2 sm:flex-row">
                  <Label htmlFor={LINK_FIELD} className="sr-only">{t.linkFieldLabel}</Label>
                  <Input
                    id={LINK_FIELD}
                    readOnly
                    value={link}
                    className="font-mono text-xs"
                    onFocus={(event) => event.target.select()}
                  />
                  <Button type="button" variant="outline" className="sm:w-fit" onClick={() => void copyLink()}>
                    {copied ? t.copied : t.copyLink}
                  </Button>
                </div>
                {copyFailed ? (
                  <p className="mt-2 text-sm text-warning" role="status">{t.copyFailed}</p>
                ) : null}
              </AlertDescription>
            </Alert>
            <DialogFooter>
              <Button type="button" onClick={() => close(false)}>{t.close}</Button>
            </DialogFooter>
          </div>
        ) : (
          <form className="flex flex-col gap-4" onSubmit={submit} noValidate>
            <div className="flex flex-col gap-2">
              <Label htmlFor={EMAIL_FIELD}>{t.inviteEmailLabel}</Label>
              <Input id={EMAIL_FIELD} type="email" autoComplete="off" {...register("email") /* i18n-ok: form field name, code */} />
              {errors.email ? (
                <p className="text-sm text-danger" aria-live="polite">
                  {errors.email.message === "invalid" /* i18n-ok: schema error token, code */ ? t.inviteEmailInvalid : t.emailRequired}
                </p>
              ) : null}
            </div>
            <div className="flex flex-col gap-2">
              <span id="invite-role-label" className="text-sm font-medium text-ink">{t.inviteRoleLabel}</span>
              <p className="text-sm text-ink" aria-labelledby="invite-role-label">
                {t.inviteRoleValue}
                <span className="mt-1 block text-ink-muted">{t.inviteRoleNote}</span>
              </p>
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor={EXPIRY_FIELD}>{t.inviteExpiryLabel}</Label>
              <Controller
                name="expiry_in_days"
                control={control}
                render={({ field }) => (
                  <Select
                    value={String(field.value)}
                    onValueChange={(value) => field.onChange(Number(value))}
                  >
                    <SelectTrigger id={EXPIRY_FIELD}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {EXPIRY_CHOICES.map((days) => (
                        <SelectItem key={days} value={String(days)}>
                          {interpolate(t.expiryDays, { days })}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                )}
              />
            </div>
            {failure !== null ? (
              <p className="text-sm text-danger" role="alert">{failure}</p>
            ) : null}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => close(false)}>
                {t.cancel}
              </Button>
              <Button type="submit" disabled={isSubmitting}>
                {isSubmitting ? t.inviting : t.inviteSubmit}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
