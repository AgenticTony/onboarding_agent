/**
 * The `next` parameter of `/auth/callback`: a relative path on this origin,
 * or the fallback `/`.
 *
 * Browsers treat `\` as `/`, decode `%2f` and `%5c`, and follow `//host`
 * as a protocol-relative URL — so every one of those shapes is an open
 * redirect waiting to happen and is refused here, in the raw value and in
 * its decoded form. A refused value falls back to `/`; the caller never
 * has to handle a refusal it cannot show.
 */

/** The longest `next` worth honouring: everything longer is refused. */
const MAX_LENGTH = 2048;

/** C0 controls and DEL: the URL parser deletes them before it reads the authority. */
const CONTROL = /[\u0000-\u001f\u007f]/;

/**
 * Validate a `next` value as a same-origin relative path.
 *
 * @param raw - The query parameter, or nothing.
 * @returns The value to redirect to: the raw input when it is safe, `/`
 *   otherwise. The original string is returned, never the decoded form, so
 *   what the user navigates to is what was validated.
 */
export function safeNextPath(raw: string | null | undefined): string {
  if (typeof raw !== "string" || raw === "" || raw.length > MAX_LENGTH) return "/";
  // A tab, CR or LF anywhere turns "//" invisible to the URL parser:
  // "/\t/evil.example" IS "//evil.example" to the browser. Every control
  // character is refused before anything else is even looked at.
  if (CONTROL.test(raw)) return "/";
  if (looksUnsafe(raw)) return "/";
  let decoded: string;
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    return "/"; // a malformed escape is not a path
  }
  if (CONTROL.test(decoded)) return "/";
  if (decoded !== raw && looksUnsafe(decoded)) return "/";
  if (!decoded.startsWith("/")) return "/";
  return raw;
}

/**
 * Does a value read like anything but a plain same-site path?
 *
 * Checked on both the raw and the decoded value, so an escape that decodes
 * into a separator never survives.
 */
function looksUnsafe(value: string): boolean {
  if (!value.startsWith("/")) return true;
  if (value.startsWith("//")) return true; // protocol-relative
  if (value.startsWith("/\\")) return true;
  if (value.includes("\\")) return true; // browsers read \ as /
  const lower = value.toLowerCase();
  if (lower.includes("%2f") || lower.includes("%5c")) return true;
  if (value.includes("://")) return true;
  if (value.includes("\0")) return true;
  return false;
}
