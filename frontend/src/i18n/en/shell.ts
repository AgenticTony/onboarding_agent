/**
 * Copy for the shells: the gated admin and client layouts, their loading
 * and error states, the no-access page and the cannot-reach page.
 */
export const shell = {
  adminTitle: "Admin",
  adminIntro: "The organisation's projects and invitations.",
  clientTitle: "Your project",
  clientIntro: "The project you were invited to.",
  loading: "Loading…",
  error: "Something went wrong showing this page.",
  errorRetry: "Try again",
  clientLoading: "Loading your project…",
  clientError: "Something went wrong showing your project.",
  noAccessTitle: "You do not have access",
  noAccessBody:
    "Your account is signed in, but it is not an active member of an organisation or a project. Ask the person who invited you to check your membership.",
  forbiddenTitle: "This account cannot be given a single view",
  forbiddenBody:
    "The account's memberships do not name exactly one organisation, so the portal cannot show it one workspace. Ask your administrator to correct the memberships.",
  wrongShellTitle: "This is not your part of the portal",
  wrongShellAdminBody:
    "This area is for the organisation's internal users. If you were invited as a client, follow the link in your invitation email.",
  wrongShellClientBody:
    "This area is for invited clients. Internal users work from the admin screens.",
  unreachableTitle: "The service cannot be reached just now",
  unreachableBody:
    "The portal could not reach the service behind it. This is not about your access — please try again in a moment.",
  unreachableRetry: "Try again",
  signOut: "Sign out",
};
