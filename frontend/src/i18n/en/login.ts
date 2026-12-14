/**
 * Copy for the sign-in screen.
 *
 * One dictionary file per screen or feature, composed by
 * `src/i18n/index.ts`, so two work orders never edit the same file.
 */
export const login = {
  metaTitle: "Sign in",
  title: "Sign in to the portal",
  intro: "Enter your email address and we will send you a sign-in link.",
  emailLabel: "Email address",
  emailPlaceholder: "name@organisation.example",
  emailRequired: "Enter your email address.",
  emailInvalid: "That address does not look right.",
  submit: "Send sign-in link",
  submitting: "Sending…",
  sentTitle: "Check your email",
  sentBody:
    "If an account exists for that address, a sign-in link is on its way. Links are limited to one a minute per address; if none arrives, wait and try again.",
  sentAnother: "Use a different address",
};
