/**
 * The interview's estimated duration, as one pure function of the work
 * left (WO-10 AC-4).
 *
 * The estimate is honest about being one: it is derived from the number
 * of essential discovery slots still uncovered, at a fixed number of
 * minutes per slot, rounded up to a granularity fine enough to be useful
 * and coarse enough to be believable. Nothing here reads a database,
 * calls a model or knows anything about a project beyond the count it is
 * given.
 *
 * The counts of framework v1's slots are constants pinned by tests that
 * read `backend/app/discovery/framework/v1.py` and count its slot
 * triples, so they cannot drift from the framework the backend actually
 * serves. A change to v1 is a new version, never an edit; when v2 comes,
 * these pins go red on purpose.
 */

/** Framework v1's areas: ten, one per PRD §3 section. */
export const FRAMEWORK_V1_AREAS = 10;

/** Framework v1's slots, essential and optional together: 45. */
export const FRAMEWORK_V1_SLOTS = 45;

/** Framework v1's essential slots: 33 — the completion contract. */
export const FRAMEWORK_V1_ESSENTIAL_SLOTS = 33;

/**
 * The minutes one essential slot is expected to take. This is copy, not
 * measurement: a named constant beside the function, changed by editing
 * this line and nothing else.
 */
export const MINUTES_PER_SLOT = 3;

/**
 * The granularity the estimate is rounded up to, in minutes. Fifteen
 * minutes: an interview takes about a quarter of an hour more or less
 * than any honest point estimate of it.
 */
export const ESTIMATE_GRANULARITY_MINUTES = 15;

/**
 * Estimate the minutes a discovery interview still needs.
 *
 * @param uncoveredEssentialSlots - How many essential slots are still
 *   uncovered. Zero is zero; a count that is not a whole, finite,
 *   non-negative number is refused, never estimated.
 * @returns Whole minutes, rounded up to the granularity; zero for zero.
 * @throws RangeError for a negative, fractional, infinite or NaN count.
 */
export function estimateMinutes(uncoveredEssentialSlots: number): number {
  if (!Number.isInteger(uncoveredEssentialSlots) || uncoveredEssentialSlots < 0) {
    throw new RangeError(
      `uncoveredEssentialSlots must be a whole, non-negative number, got ${String(uncoveredEssentialSlots)}`); // i18n-ok: developer-facing programming error, never rendered
  }
  if (uncoveredEssentialSlots === 0) {
    return 0;
  }
  const raw = uncoveredEssentialSlots * MINUTES_PER_SLOT;
  return Math.ceil(raw / ESTIMATE_GRANULARITY_MINUTES) * ESTIMATE_GRANULARITY_MINUTES;
}

/**
 * Format a duration in minutes as a person reads it.
 *
 * @param minutes - Whole minutes; zero renders as zero.
 * @returns "45 min", "1 h 30 min", "2 h".
 */
export function formatDuration(minutes: number): string {
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours === 0) return `${minutes} min`; // i18n-ok: numeric formatting; the dictionary copy wraps it
  if (rest === 0) return `${hours} h`; // i18n-ok: numeric formatting; the dictionary copy wraps it
  return `${hours} h ${rest} min`; // i18n-ok: numeric formatting; the dictionary copy wraps it
}
