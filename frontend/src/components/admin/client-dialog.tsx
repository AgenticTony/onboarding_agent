"use client";

/**
 * The client creation dialog (WO-09 AC-2).
 *
 * React Hook Form on the shared Zod schema; the submit goes through
 * `apiFetch`, the one door to the API. A duplicate name is surfaced
 * against the loaded clients as a warning — the server does not refuse
 * one, so the submit stays enabled and the server's answer is what
 * renders.
 */

import { useState, type ReactElement } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { useT } from "@/i18n/useT";
import { apiFetchJson } from "@/lib/api/apiFetch";
import { apiErrorMessage, ApiError } from "@/lib/api/errors";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./dialog";
import { ClientCreateSchema, type ClientCreateValues } from "./schemas";
import { duplicateClientName } from "./derivers";
import type { ClientRow } from "./types";

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const CLIENTS_ROUTE = "/v1/admin/clients";

/**
 * The dialog. Accepts a `fetchImpl` so tests can replace the transport;
 * the prop never reaches production use.
 */
export function ClientDialog(props: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The control that opens the dialog: Radix returns focus to it on close. */
  trigger: ReactElement;
  clients: readonly ClientRow[];
  onCreated: (client: ClientRow) => void;
  fetchImpl?: typeof globalThis.fetch;
}) {
  const t = useT().admin;
  const errorCopy = useT().apiErrors;
  const [failure, setFailure] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    reset,
    watch,
    formState: { errors, isSubmitting },
  } = useForm<ClientCreateValues>({
    resolver: zodResolver(ClientCreateSchema),
    defaultValues: { name: "", contact_email: "" },
  });

  const duplicate = duplicateClientName(props.clients, watch("name"));

  /** One copy line per field: the name's too-long line is not the
   * email's (each field names its own limit). */
  const nameMessage = (message: string | undefined): string =>
    message === "tooLong" ? t.nameTooLong : message === "required" ? t.nameRequired : "";
  const emailMessage = (message: string | undefined): string =>
    message === "tooLong" ? t.emailTooLong : message === "invalid" ? t.emailInvalid : "";

  const submit = handleSubmit(async (values) => {
    setFailure(null);
    try {
      const created = await apiFetchJson<ClientRow>(
        CLIENTS_ROUTE,
        {
          method: "POST",
          body: JSON.stringify({
            name: values.name,
            contact_email: values.contact_email === "" ? null : values.contact_email,
          }),
        },
        { fetch: props.fetchImpl },
      );
      reset({ name: "", contact_email: "" });
      props.onCreated(created);
      props.onOpenChange(false);
    } catch (error) {
      setFailure(error instanceof ApiError ? apiErrorMessage(errorCopy, error) : errorCopy.offline);
    }
  });

  /** The one close path: Escape, outside click, Cancel and success all
   * clear the form and the failure, then tell the screen. */
  const close = (open: boolean): void => {
    if (!open) {
      setFailure(null);
      reset({ name: "", contact_email: "" });
    }
    props.onOpenChange(open);
  };

  return (
    <Dialog open={props.open} onOpenChange={close}>
      <DialogTrigger asChild>{props.trigger}</DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t.clientDialogTitle}</DialogTitle>
          <DialogDescription>{t.clientDialogDescription}</DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-4" onSubmit={submit} noValidate>
          <div className="flex flex-col gap-2">
            <Label htmlFor="client-name">{t.clientNameLabel}</Label>
            <Input id="client-name" autoComplete="off" {...register("name") /* i18n-ok: form field name, code */} />
            {errors.name ? (
              <p className="text-sm text-danger" aria-live="polite">{nameMessage(errors.name.message)}</p>
            ) : null}
            {duplicate && !errors.name ? (
              <p className="text-sm text-warning" role="status">{t.duplicateName}</p>
            ) : null}
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="client-email">{t.clientEmailLabel}</Label>
            <Input id="client-email" type="email" autoComplete="off" {...register("contact_email") /* i18n-ok: form field name, code */} />
            {errors.contact_email ? (
              <p className="text-sm text-danger" aria-live="polite">{emailMessage(errors.contact_email.message)}</p>
            ) : null}
          </div>
          {failure !== null ? (
            <p className="text-sm text-danger" role="alert">{failure}</p>
          ) : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => close(false)}>
              {t.cancel}
            </Button>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting ? t.creating : t.clientSubmit}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
