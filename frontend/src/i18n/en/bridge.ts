/**
 * The bridge's own error bodies: JSON in the backend's one error shape,
 * never rendered directly (the browser maps them through the apiErrors
 * copy). They live in the dictionary all the same, so no English sits in
 * code and a future language swaps them with everything else.
 */
export const bridge = {
  originRefused: "The request was refused because it did not come from this site.",
  notFound: "No such route.",
  noSession: "Sign in to use this.",
  unreachable: "The service behind the portal cannot be reached right now.",
  misconfigured: "The portal is not configured correctly. This is not about your session.",
};
