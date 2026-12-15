"use client";

/**
 * The project creation dialog (WO-09 AC-2).
 *
 * The client is a Radix Select driven through React Hook Form's
 * `Controller` (a controlled component that exposes no native ref);
 * the title and description are plain inputs. The posted body is the
 * backend's closed model exactly: `client_id`, `title`, and a
 * description that is null when empty.
 */

import { useState, type ReactElement } from "react";
import { Controller, useForm } from "react-hook-form";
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
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./select";
import { ProjectCreateSchema, type ProjectCreateValues } from "./schemas";
import type { ClientRow, ProjectRow } from "./types";

/** Route tokens, kept out of the JSX so they stay code and not copy. */
const PROJECTS_ROUTE = "/v1/admin/projects";
/** Field ids, kept out of the JSX so they stay code and not copy. */
const CLIENT_FIELD = "project-client";
const TITLE_FIELD = "project-title";
const DESCRIPTION_FIELD = "project-description";

/** The classes a bare textarea needs to look like the Input primitive. */
const TEXTAREA_CLASSES =
  "flex min-h-20 w-full rounded-control border border-line bg-surface-raised px-3 py-2 text-sm text-ink transition-colors placeholder:text-ink-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"; // i18n-ok: class list, the same shape cva arguments carry

/**
 * The dialog. Accepts a `fetchImpl` so tests can replace the transport;
 * the prop never reaches production use.
 */
export function ProjectDialog(props: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The control that opens the dialog: Radix returns focus to it on close. */
  trigger: ReactElement;
  clients: readonly ClientRow[];
  onCreated: (project: ProjectRow) => void;
  fetchImpl?: typeof globalThis.fetch;
}) {
  const t = useT().admin;
  const errorCopy = useT().apiErrors;
  const [failure, setFailure] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    reset,
    control,
    formState: { errors, isSubmitting },
  } = useForm<ProjectCreateValues>({
    resolver: zodResolver(ProjectCreateSchema),
    defaultValues: { client_id: "", title: "", description: "" },
  });

  /** One copy line per field and token: no inferring the field from
   * whichever error happens to be set. */
  const messageFor = (field: "title" | "description", message: string | undefined): string => {
    if (field === "title") return message === "tooLong" ? t.titleTooLong : t.titleRequired;
    return t.descriptionTooLong;
  };

  const submit = handleSubmit(async (values) => {
    setFailure(null);
    try {
      const created = await apiFetchJson<ProjectRow>(
        PROJECTS_ROUTE,
        {
          method: "POST",
          body: JSON.stringify({
            client_id: values.client_id,
            title: values.title,
            description: values.description === "" ? null : values.description,
          }),
        },
        { fetch: props.fetchImpl },
      );
      reset({ client_id: "", title: "", description: "" });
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
      reset({ client_id: "", title: "", description: "" });
    }
    props.onOpenChange(open);
  };

  return (
    <Dialog open={props.open} onOpenChange={close}>
      <DialogTrigger asChild>{props.trigger}</DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t.projectDialogTitle}</DialogTitle>
          <DialogDescription>{t.projectDialogDescription}</DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-4" onSubmit={submit} noValidate>
          <div className="flex flex-col gap-2">
            <Label htmlFor={CLIENT_FIELD}>{t.projectClientLabel}</Label>
            <Controller
              name="client_id"
              control={control}
              render={({ field }) => (
                <Select value={field.value} onValueChange={field.onChange}>
                  <SelectTrigger id={CLIENT_FIELD} disabled={props.clients.length === 0}>
                    <SelectValue placeholder={t.projectClientPlaceholder} />
                  </SelectTrigger>
                  <SelectContent>
                    {props.clients.map((client) => (
                      <SelectItem key={client.id} value={client.id}>
                        {client.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            />
            {props.clients.length === 0 ? (
              <p className="text-sm text-ink-muted" id="no-clients-hint">{t.noClients}</p>
            ) : null}
            {errors.client_id ? (
              <p className="text-sm text-danger" aria-live="polite">{t.clientRequired}</p>
            ) : null}
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor={TITLE_FIELD}>{t.projectTitleLabel}</Label>
            <Input id={TITLE_FIELD} autoComplete="off" {...register("title") /* i18n-ok: form field name, code */} />
            {errors.title ? (
              <p className="text-sm text-danger" aria-live="polite">{messageFor("title" /* i18n-ok: field discriminator, code */, errors.title.message)}</p>
            ) : null}
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor={DESCRIPTION_FIELD}>{t.projectDescriptionLabel}</Label>
            <textarea id={DESCRIPTION_FIELD} className={TEXTAREA_CLASSES} rows={3} {...register("description") /* i18n-ok: form field name, code */} />
            {errors.description ? (
              <p className="text-sm text-danger" aria-live="polite">{messageFor("description" /* i18n-ok: field discriminator, code */, errors.description.message)}</p>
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
              {isSubmitting ? t.creating : t.projectSubmit}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
