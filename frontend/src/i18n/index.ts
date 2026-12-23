/**
 * The one i18n module.
 *
 * Dictionary files live one per screen or feature under `en/` and are
 * composed here, so parallel work orders never edit the same file. Server
 * components read the dictionary through `getDictionary`; client
 * components use the `useT()` hook from `src/i18n/useT.tsx`. The scanner
 * test (`tests/wo03_i18n.test.ts`) fails on hard-coded English outside
 * these dictionaries.
 */
import { home } from "./en/home";
import { login } from "./en/login";
import { auth, signInRoute, signOutRoute, inviteRoute } from "./en/auth";
import { shell } from "./en/shell";
import { apiErrors } from "./en/api-errors";
import { bridge } from "./en/bridge";
import { admin } from "./en/admin";
import { invite } from "./en/invite";
import { landing } from "./en/landing";
import { privacyNotice } from "./en/privacy";

export const dictionaries = {
  en: {
    home, login, auth, signInRoute, signOutRoute, inviteRoute, shell, apiErrors, bridge, admin,
    invite, landing, privacyNotice,
  },
} as const;

export type Locale = keyof typeof dictionaries;
export type Dictionary = (typeof dictionaries)["en"];

/**
 * Return the composed dictionary for a locale.
 *
 * @param locale - One of the composed locales; defaults to `"en"`.
 * @returns The typed dictionary; nested screens are plain objects of strings.
 */
export function getDictionary(locale: Locale = "en"): Dictionary {
  return dictionaries[locale];
}

/**
 * Replace `{name}` placeholders in a dictionary string.
 *
 * Fails early on both sides of a mismatch: a placeholder without a
 * parameter, and a parameter no placeholder uses.
 *
 * @param template - The dictionary string, with `{name}` placeholders.
 * @param params - The values to substitute.
 * @returns The interpolated string.
 * @throws {Error} Naming the missing or unused parameter.
 */
export function interpolate(
  template: string,
  params: Record<string, string | number>,
): string {
  const used = new Set<string>();
  const result = template.replace(
    /\{([a-zA-Z][a-zA-Z0-9_]*)\}/g,
    (_match: string, key: string): string => {
      if (!Object.hasOwn(params, key)) {
        throw new Error(`interpolate: no parameter "${key}" for template "${template}"`); // i18n-ok: developer-facing programming error, never rendered
      }
      used.add(key);
      return String(params[key]);
    },
  );
  for (const key of Object.keys(params)) {
    if (!used.has(key)) {
      throw new Error(`interpolate: parameter "${key}" is not used by template "${template}"`); // i18n-ok: developer-facing programming error, never rendered
    }
  }
  return result;
}
