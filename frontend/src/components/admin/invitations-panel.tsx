"use client";

/**
 * The invitations panel (WO-09 AC-4): one project's invitations, their
 * derived statuses, the invite control and revocation with a
 * confirmation step.
 *
 * Who may revoke is the order's rule, applied on the role
 * `/v1/auth/me` reported: an owner or an admin. The server would also
 * let an analyst revoke — the control is simply not offered there, and
 * a server refusal renders inline like any other error.
 */

import { useCallback, useEffect, useState } from "react";

import { useT } from "@/i18n/useT";
import { apiFetchJson } from "@/lib/api/apiFetch";
import { apiErrorMessage, ApiError } from "@/lib/api/errors";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "./table";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./dialog";
import { InviteDialog } from "./invite-dialog";
import {
  formatDate,
  invitationRevocable,
  invitationStatus,
} from "./derivers";
import type { InvitationRow, ProjectRow } from "./types";

/** Field ids, kept out of the JSX so they stay code and not copy. */
const FAILURE_REGION = "invitations-failure";

/**
 * The per-row revoke confirmation: its own dialog with its own trigger,
 * so Radix's close path returns focus to the exact control that opened
 * it (the order's accessibility rule).
 */
function RevokeDialog(props: {
  invitation: InvitationRow;
  projectId: string;
  onRevoked: (invitation: InvitationRow) => void;
  onFailed: (message: string) => void;
  fetchImpl?: typeof globalThis.fetch;
}) {
  const t = useT().admin;
  const errorCopy = useT().apiErrors;
  const [open, setOpen] = useState(false);
  const [revoking, setRevoking] = useState(false);

  const confirmRevoke = async (): Promise<void> => {
    setRevoking(true);
    try {
      const answer = await apiFetchJson<InvitationRow>(
        `/v1/admin/projects/${props.projectId}/invitations/${props.invitation.id}/revoke`,
        { method: "POST" },
        { fetch: props.fetchImpl },
      );
      props.onRevoked(answer);
      setOpen(false);
    } catch (error) {
      props.onFailed(error instanceof ApiError ? apiErrorMessage(errorCopy, error) : errorCopy.offline);
      setOpen(false);
    } finally {
      setRevoking(false);
    }
  };

  const revocable = invitationRevocable(props.invitation);

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        {/* aria-disabled, not disabled: the control stays focusable, so
         * the focus Radix returns to it after a successful revoke (which
         * just made it unavailable) lands inside the panel instead of on
         * the page body. A click on the unavailable control opens
         * nothing and posts nothing: preventDefault stops the trigger. */}
        <Button
          variant="outline"
          aria-disabled={!revocable}
          className="aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
          onClick={(event) => {
            if (!revocable) event.preventDefault();
          }}
        >
          {t.revoke}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t.revokeTitle}</DialogTitle>
          <DialogDescription>{t.revokeBody} {props.invitation.email}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)}>
            {t.cancel}
          </Button>
          <Button variant="destructive" disabled={revoking} onClick={() => void confirmRevoke()}>
            {t.revokeConfirm}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * The panel. Accepts a `fetchImpl` so tests can replace the transport;
 * the prop never reaches production use.
 */
export function InvitationsPanel(props: {
  project: ProjectRow;
  canRevoke: boolean;
  fetchImpl?: typeof globalThis.fetch;
}) {
  const t = useT().admin;
  const [invitations, setInvitations] = useState<InvitationRow[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [revokeFailure, setRevokeFailure] = useState<string | null>(null);

  const load = useCallback(async (quiet: boolean = false) => {
    if (!quiet) setInvitations(null);
    try {
      const answer = await apiFetchJson<InvitationRow[]>(
        `/v1/admin/projects/${props.project.id}/invitations`,
        {},
        { fetch: props.fetchImpl },
      );
      setInvitations(answer);
    } catch {
      setFailed(true);
    }
  }, [props.project.id, props.fetchImpl]);

  useEffect(() => {
    // Reading the API on mount is the effect's subscription to an external
    // system; every setState in `load` sits behind an `await`, none runs in
    // the effect's own tick. The rule cannot see through the async call.
    // eslint-disable-next-line react-hooks/set-state-in-effect -- mount-time read of an external API; every setState in `load` sits behind an await
    void load();
  }, [load]);

  /** The retry a person clicks: it shows the loading state again by hand
   * (the mount already starts in it; setting it inside the effect would
   * cascade renders). */
  const retry = (): void => {
    setInvitations(null);
    setFailed(false);
    void load();
  };

  const onInvitationCreated = (created: InvitationRow): void => {
    // A plain row (the dialog stripped the token), shown at once; then
    // the list is re-read quietly, because the server revoked the
    // address's earlier pending invitations in the same transaction and
    // those rows must show their truth.
    setInvitations((previous) => [created, ...(previous ?? [])]);
    void load(true);
  };

  const onInvitationRevoked = (revoked: InvitationRow): void => {
    setInvitations((previous) =>
      (previous ?? []).map((invitation) => (invitation.id === revoked.id ? revoked : invitation)),
    );
    setRevokeFailure(null);
  };

  return (
    <section className="flex flex-col gap-4" aria-labelledby="invitations-heading">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="invitations-heading" className="text-heading text-ink">{t.invitationsHeading}</h2>
          <p className="text-sm text-ink-muted">{t.invitationsIntro}</p>
        </div>
        <InviteDialog
          open={inviteOpen}
          onOpenChange={setInviteOpen}
          trigger={<Button>{t.invite}</Button>}
          projectId={props.project.id}
          onCreated={onInvitationCreated}
          fetchImpl={props.fetchImpl}
        />
      </div>

      {revokeFailure !== null ? (
        <p id={FAILURE_REGION} className="text-sm text-danger" role="alert">{revokeFailure}</p>
      ) : null}

      {invitations === null && !failed ? (
        <p className="text-ink-muted" role="status">{t.invitationsLoading}</p>
      ) : null}
      {failed ? (
        <div className="flex flex-col items-start gap-2">
          <p className="text-danger" role="alert">{t.invitationsError}</p>
          <Button variant="outline" onClick={retry}>{t.retry}</Button>
        </div>
      ) : null}

      {invitations !== null && invitations.length === 0 ? (
        <p className="text-ink-muted">{t.invitationsEmpty}</p>
      ) : null}

      {invitations !== null && invitations.length > 0 ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnEmail}</TableHead>
              <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnStatus}</TableHead>
              <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnCreated}</TableHead>
              <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnExpires}</TableHead>
              {props.canRevoke ? <TableHead scope="col" /* i18n-ok: HTML axis token, not copy */>{t.columnActions}</TableHead> : null}
            </TableRow>
          </TableHeader>
          <TableBody>
            {invitations.map((invitation) => {
              const status = invitationStatus(invitation);
              return (
                <TableRow key={invitation.id}>
                  <TableCell label={t.columnEmail}>{invitation.email}</TableCell>
                  <TableCell label={t.columnStatus}>{t.invitationStatus[status]}</TableCell>
                  <TableCell label={t.columnCreated}>{formatDate(invitation.created_at)}</TableCell>
                  <TableCell label={t.columnExpires}>{formatDate(invitation.expires_at)}</TableCell>
                  {props.canRevoke ? (
                    <TableCell label={t.columnActions}>
                      <RevokeDialog
                        invitation={invitation}
                        projectId={props.project.id}
                        onRevoked={onInvitationRevoked}
                        onFailed={setRevokeFailure}
                        fetchImpl={props.fetchImpl}
                      />
                    </TableCell>
                  ) : null}
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      ) : null}
    </section>
  );
}
