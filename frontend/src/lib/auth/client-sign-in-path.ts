/**
 * Where a visitor without a session is sent from the client shell.
 *
 * WO-10's value: a client's way in is their invitation link, so the
 * shell sends them to the invitation entry — a page that says a link is
 * needed, with a contact hint — never to the internal sign-in page a
 * client has no address for.
 */
export const CLIENT_SIGN_IN_PATH = "/invite";
