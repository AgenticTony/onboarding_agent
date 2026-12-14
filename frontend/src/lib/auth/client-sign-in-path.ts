/**
 * Where a visitor without a session is sent from the client shell.
 *
 * One constant, because WO-10 replaces it: the client's sign-in arrives on
 * the invitation route, and only that order changes this line.
 */
export const CLIENT_SIGN_IN_PATH = "/login";
