"use client";

/**
 * The client-side entry into the dictionaries.
 *
 * Components rendered on the server read the dictionary through
 * `getDictionary()` (from `@/i18n`); components that run in the browser
 * call `useT()`. The locale context starts unset and falls back to `en`
 * until a later work order wires locale routing to a provider.
 */
import { createContext, useContext, type ReactNode } from "react";

import { getDictionary, type Dictionary, type Locale } from "./index";

const LocaleContext = createContext<Locale | null>(null);

/**
 * Provide a locale to a client subtree.
 *
 * @param props - `locale` to provide and the `children` to wrap.
 * @returns The provider element.
 */
export function I18nProvider({ locale, children }: { locale: Locale; children: ReactNode }) {
  return <LocaleContext.Provider value={locale}>{children}</LocaleContext.Provider>;
}

/**
 * Read the composed dictionary for the current locale.
 *
 * @returns The typed dictionary; every screen is a plain object of strings.
 */
export function useT(): Dictionary {
  const locale = useContext(LocaleContext);
  return getDictionary(locale ?? "en");
}
