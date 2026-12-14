/**
 * Copy for API errors as a user meets them, one per state. Every template
 * may quote the request id as {requestId}, so support can find the log
 * line the user saw.
 */
export const apiErrors = {
  unauthorized: "Your session has ended. Sign in again. (Reference: {requestId})",
  forbidden: "You do not have access to do that. (Reference: {requestId})",
  notFound: "That does not exist, or you may not see it. (Reference: {requestId})",
  conflict: "That changed underneath you — reload and try again. (Reference: {requestId})",
  validation: "Something in what was sent did not validate. (Reference: {requestId})",
  rateLimited: "Too many attempts in a short time — wait a little and try again. (Reference: {requestId})",
  offline: "The service cannot be reached just now. Try again in a moment.",
  unavailable: "The service cannot be reached just now. Try again in a moment. (Reference: {requestId})",
};
