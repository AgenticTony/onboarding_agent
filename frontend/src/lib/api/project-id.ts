/**
 * What a project id looks like (WO-10). One definition for the browser
 * and the server: an id is checked before a page is opened with it or a
 * request is made for it.
 */

/** A UUID, exactly: the shape of every project id, and of nothing else. */
const PROJECT_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Is this value one project id, exactly?
 *
 * @param value - The path segment, or the id an answer carried.
 * @returns True only for a well-formed id.
 */
export function isProjectId(value: string): boolean {
  return PROJECT_ID.test(value);
}
