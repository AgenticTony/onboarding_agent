/**
 * Copy for the invitation page (WO-10): what a link opens, the consent,
 * the sign-in by emailed code, and every state a client can meet.
 *
 * One dictionary file per screen or feature, composed by
 * `src/i18n/index.ts`, so two work orders never edit the same file.
 */
export const invite = {
  metaTitle: "Your invitation",
  heading: "You are invited",
  intro: "Answer a short interview about your project. Nothing is sent until you agree below.",
  loading: "Opening your invitation…",
  openingTitle: "Opening your project…",
  /** The consent checkbox and what it gates. */
  consentLabel: "I have read the privacy notice and agree to take part",
  consentRequired: "Please read the privacy notice and agree before continuing.",
  continueLabel: "Continue",
  /** Asking for the code. */
  sendCode: "Email my sign-in code",
  codeSentTitle: "Check your email",
  codeSentBody: "A six-digit code is on its way to {maskedEmail}. You can type it or follow the link in the same email.",
  /** The entry opened without a new code: the person may hold an earlier one. */
  codeEntryTitle: "Enter your code",
  codeEntryBody: "No new code was sent just now. If you already have one from an earlier email to {maskedEmail}, type it here.",
  codeLabel: "Six-digit code",
  codeHint: "The code goes to the invited address, {maskedEmail}. It works once.",
  verifyCode: "Verify the code",
  codeRejected: "That code is not right, or it has expired. Check the newest email and try again.",
  codeNotSent: "The code could not be sent. Please try again.",
  verifyUnavailable: "The code could not be checked just now. Please try again. (Reference: {requestId})",
  resend: "Send a new code",
  resendIn: "You can ask for a new code in {seconds} s",
  /** Waiting and service states. */
  rateLimitedTitle: "Too many attempts",
  rateLimitedBody: "Too many attempts in a short time. Try again in {seconds} seconds.",
  /** For a limit whose waiting time nobody named: no number is invented. */
  rateLimitedBodyNoTime: "Too many attempts in a short time. Wait a few minutes and try again.",
  offlineTitle: "The service cannot be reached just now",
  offlineBody: "This is not about your invitation. Wait a moment and try again.",
  unavailableTitle: "The service is unavailable",
  unavailableBody: "The portal could not open your invitation just now. Nothing you did was wrong — please try again.",
  retry: "Try again",
  /** After sign-in: acceptance, consent, and where it stops. */
  acceptStoppedTitle: "Your invitation is not open yet",
  refused: "The invitation could not be accepted. (Reference: {requestId})",
  refusedNoId: "The invitation could not be accepted.",
  acceptUnavailable: "The service could not be reached to finish accepting. Your sign-in worked — please try again. (Reference: {requestId})",
  sessionEnded: "Your session has ended. Ask for a new code to sign in again.",
  /** The four statuses. */
  expiredTitle: "This invitation has expired",
  expiredBody: "Invitations are open for a limited time, and this one's time has passed.",
  revokedTitle: "This invitation was withdrawn",
  revokedBody: "The organisation that sent it has withdrawn this invitation.",
  usedTitle: "This invitation was already accepted",
  usedBody: "The project it opens is ready for you — sign in to continue where you left off.",
  /** Unknown links and the way in without one. */
  notFoundTitle: "This invitation link is not valid",
  notFoundBody: "The link may be incomplete, or the invitation may have been removed.",
  contactHint: "Ask {organisation} for a new invitation.",
  contactUnknownHint: "Ask the organisation that invited you for a new link.",
  noLinkTitle: "You need an invitation link",
  noLinkBody: "The address of this page is missing its invitation. Open the link from your invitation email, in full.",
  /** The privacy notice's own heading, above its sections. */
  noticeTitle: "Privacy notice",
  /** Labels for the preview's three facts. */
  projectLabel: "Project",
  organisationLabel: "From",
  sentToLabel: "Sent to",
};
