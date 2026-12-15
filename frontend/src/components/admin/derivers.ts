/**
 * Pure derivations for the admin screens (WO-09): sorting, status
 * labels, the invitation-status rule, the duplicate-name check and date
 * formatting. Nothing here reaches the network, the clock excepted.
 */

import type { ClientRow, InvitationCreatedRow, InvitationRow, ProjectRow } from "./types";

/** The closed set of project statuses, exactly the backend's own. */
export const PROJECT_STATUSES = [
  "draft",
  "invited",
  "in_progress",
  "discovery_complete",
  "in_review",
  "approved",
  "handed_over",
  "archived",
] as const;

export type ProjectStatus = (typeof PROJECT_STATUSES)[number];

/** The expiry choices the invitation dialog offers, within 1–90 days. */
export const EXPIRY_CHOICES = [1, 7, 14, 30, 60, 90] as const;

/** The expiry a fresh invitation dialog starts with. */
export const DEFAULT_EXPIRY_DAYS = 14;

/**
 * Sort projects newest first, so a just-created project lands on top.
 *
 * The backend answers oldest first; the screen wants the opposite.
 *
 * @param projects - The rows as they arrived.
 * @returns A new array, newest `created_at` first, id as the tiebreak.
 */
export function sortProjectsNewestFirst(projects: readonly ProjectRow[]): ProjectRow[] {
  return [...projects].sort((a, b) => {
    const byDate = Date.parse(b.created_at) - Date.parse(a.created_at);
    if (byDate !== 0) return byDate;
    // Same instant: keep the backend's own order (created_at, id).
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  });
}

/**
 * The label a user sees for one project status.
 *
 * @param labels - The dictionary's status labels.
 * @param status - The status as the backend spells it.
 * @returns The label, or the raw status when it is not one of the eight
 *   (display only — an unknown status is shown as itself, never as a
 *   guess).
 */
export function projectStatusLabel(labels: Record<ProjectStatus, string>, status: string): string {
  return (PROJECT_STATUSES as readonly string[]).includes(status)
    ? labels[status as ProjectStatus]
    : status;
}

/** The four states an invitation can be shown in. */
export type InvitationStatusValue = "pending" | "accepted" | "revoked" | "expired";

/**
 * Derive one invitation's status from the row itself, in priority order:
 * accepted beats revoked beats expired beats pending.
 *
 * @param invitation - The invitation row.
 * @param now - The clock, injectable so tests can stand still.
 * @returns `accepted` when `accepted_at` is set, else `revoked` when
 *   `revoked_at` is set, else `expired` once `expires_at` has passed
 *   (the boundary included), else `pending`.
 */
export function invitationStatus(invitation: InvitationRow, now: number = Date.now()): InvitationStatusValue {
  if (invitation.accepted_at !== null) return "accepted";
  if (invitation.revoked_at !== null) return "revoked";
  if (Date.parse(invitation.expires_at) <= now) return "expired";
  return "pending";
}

/**
 * The row the panel keeps for a just-created invitation: the creation
 * response minus its one secret.
 *
 * The link lives in the dialog's own state and dies with the dialog; a
 * row that carried `invitation_url` would keep the token in memory for as
 * long as the page is open, which is exactly what AC-3 forbids.
 *
 * @param created - The creation response, with its `invitation_url`.
 * @returns The same invitation as a plain row, no token material.
 */
export function invitationRowOf(created: InvitationCreatedRow): InvitationRow {
  return {
    id: created.id,
    project_id: created.project_id,
    email: created.email,
    role: created.role,
    expires_at: created.expires_at,
    created_at: created.created_at,
    accepted_at: created.accepted_at,
    revoked_at: created.revoked_at,
  };
}

/**
 * May this invitation still be revoked — that is, is it not terminal?
 *
 * An expired invitation cannot be un-expired and an accepted one is a
 * fact about the world; both are terminal, like a revoked one.
 *
 * @param invitation - The invitation row.
 * @param now - The clock, injectable so tests can stand still.
 * @returns False when the invitation is accepted, revoked or expired.
 */
export function invitationRevocable(invitation: InvitationRow, now: number = Date.now()): boolean {
  return invitationStatus(invitation, now) === "pending";
}

/**
 * Does a candidate client name duplicate a loaded client's name?
 *
 * The server does not refuse duplicates; this is the browser surfacing
 * what it can see, never overriding the server's answer.
 *
 * @param clients - The clients the screen has loaded.
 * @param name - The candidate name, as typed.
 * @returns True when some loaded client's name matches, case-folded and
 *   trimmed.
 */
export function duplicateClientName(clients: readonly ClientRow[], name: string): boolean {
  const folded = name.trim().toLowerCase();
  if (folded === "") return false;
  return clients.some((client) => client.name.trim().toLowerCase() === folded);
}

/** The date formatter for created columns (deterministic, one locale). */
const dateFormatter = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium" });

/**
 * Format one ISO timestamp as a plain date, "1 Dec 2026".
 *
 * An unparseable timestamp is shown as itself — a display value, never a
 * guess.
 *
 * @param iso - The timestamp as the backend answers it.
 * @returns The formatted date.
 */
export function formatDate(iso: string): string {
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? iso : dateFormatter.format(new Date(parsed));
}
