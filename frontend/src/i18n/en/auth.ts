/**
 * Copy for the authentication routes: the dead-code landing page and the
 * sign-in/sign-out routes' own JSON error bodies.
 */
export const auth = {
  callbackErrorTitle: "That sign-in link did not work",
  callbackErrorBody:
    "The link may have expired, or it may already have been used — each link works once. Request a new one from the sign-in page.",
  callbackErrorAction: "Back to sign-in",
  callbackUnavailableTitle: "The sign-in service could not be reached",
  callbackUnavailableBody:
    "The link itself is fine and has not been used. Wait a few minutes and open it again from your email.",
  callbackUnavailableAction: "Back to sign-in",
};

/** The sign-in route's own error bodies (JSON, one error shape). */
export const signInRoute = {
  originRefused: "The request was refused because it did not come from this site.",
  invalidEmail: "Enter a valid email address.",
  originUnconfigured: "Sign-in is not configured on this deployment.",
  providerUnavailable: "Sign-in is temporarily unavailable.",
};

/** The sign-out route's own error bodies (JSON, one error shape). */
export const signOutRoute = {
  originRefused: "The request was refused because it did not come from this site.",
  unavailable: "Sign-out is temporarily unavailable.",
};
