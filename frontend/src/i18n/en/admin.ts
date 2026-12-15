/**
 * Copy for the admin screens: the projects list, the client and project
 * creation forms, the invitations table, the invitation dialog and the
 * revoke confirmation (WO-09).
 */
import type { ProjectStatus } from "@/components/admin/derivers";

/** The eight statuses of the closed set, each with the label a user sees. */
const adminStatusLabels: Record<ProjectStatus, string> = {
  draft: "Draft",
  invited: "Invited",
  in_progress: "In progress",
  discovery_complete: "Discovery complete",
  in_review: "In review",
  approved: "Approved",
  handed_over: "Handed over",
  archived: "Archived",
};

export const admin = {
  projectsHeading: "Projects",
  projectsIntro: "The organisation's projects and the invitations issued for them.",
  newProject: "New project",
  newClient: "New client",
  viewInvitations: "Invitations",
  loading: "Loading the projects…",
  loadError: "The projects could not be loaded.",
  retry: "Try again",
  emptyProjects: "No projects yet. Create a client, then a project.",
  columnProject: "Project",
  columnClient: "Client",
  columnStatus: "Status",
  columnCreated: "Created",
  columnEmail: "Email",
  columnExpires: "Expires",
  columnActions: "Actions",
  status: adminStatusLabels,

  // The client form.
  clientDialogTitle: "New client",
  clientDialogDescription: "A client is the organisation you build the project for.",
  clientNameLabel: "Name",
  clientEmailLabel: "Contact email (optional)",
  clientSubmit: "Create client",
  creating: "Creating…",
  nameRequired: "Enter a name.",
  nameTooLong: "The name is too long (120 characters at most).",
  emailInvalid: "Enter a valid email address, or leave it empty.",
  emailTooLong: "The email address is too long (255 characters at most).",
  duplicateName: "A client with this name already exists.",

  // The project form.
  projectDialogTitle: "New project",
  projectDialogDescription: "A project holds one interview, its requirements and its documents.",
  projectClientLabel: "Client",
  projectClientPlaceholder: "Select a client",
  projectTitleLabel: "Title",
  projectDescriptionLabel: "Description (optional)",
  projectSubmit: "Create project",
  noClients: "There are no clients yet. Create a client first.",
  clientRequired: "Select a client.",
  titleRequired: "Enter a title.",
  titleTooLong: "The title is too long (200 characters at most).",
  descriptionTooLong: "The description is too long (20 000 characters at most).",

  // The invitations table.
  invitationsHeading: "Invitations",
  invitationsIntro: "The links this project has issued. Each link works once, for the person it was addressed to.",
  invitationsLoading: "Loading the invitations…",
  invitationsError: "The invitations could not be loaded.",
  invitationsEmpty: "No invitations yet for this project.",
  invitationStatus: {
    pending: "Pending",
    accepted: "Accepted",
    revoked: "Revoked",
    expired: "Expired",
  },

  // The invitation dialog.
  invite: "Invite",
  inviteDialogTitle: "Invite a client",
  inviteDialogDescription: "One link is created and shown once. Send it to the person it is addressed to.",
  inviteEmailLabel: "Email",
  inviteRoleLabel: "Role",
  inviteRoleValue: "Client",
  inviteRoleNote: "Every invitation is for a client of this project; the role cannot be changed.",
  inviteExpiryLabel: "Expires after",
  expiryDays: "{days} days",
  inviteSubmit: "Create invitation",
  inviting: "Creating…",
  emailRequired: "Enter an email address.",
  inviteEmailInvalid: "Enter a valid email address.",
  linkWarning: "This link is shown only once, and it cannot be shown again. Copy it now and send it to the person it is addressed to.",
  linkFieldLabel: "Invitation link",
  copyLink: "Copy link",
  copied: "Copied",
  copyFailed: "The link could not be copied. Select the text and copy it by hand before closing the dialog.",
  close: "Close",

  // Revocation.
  revoke: "Revoke",
  revokeTitle: "Revoke this invitation?",
  revokeBody: "The link stops working. The person it was addressed to will not be able to accept it.",
  revokeConfirm: "Revoke it",
  cancel: "Cancel",
};
