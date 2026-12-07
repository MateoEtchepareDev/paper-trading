import i18next from "i18next";
import { initReactI18next } from "react-i18next";

import en from "./en.json";
import es from "./es.json";

export const LANGUAGES = ["en", "es"] as const;
export type Language = (typeof LANGUAGES)[number];
export const LANGUAGE_KEY = "pt.language";

const LOCALES: Record<Language, string> = { en: "en-US", es: "es-ES" };

export function isLanguage(value: unknown): value is Language {
  return typeof value === "string" && (LANGUAGES as readonly string[]).includes(value);
}

export function localeFor(language: string): string {
  return isLanguage(language) ? LOCALES[language] : LOCALES.en;
}

export function browserStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function storedLanguage(storage: Storage | null = browserStorage()): Language {
  const value = storage?.getItem(LANGUAGE_KEY);
  return isLanguage(value) ? value : "en";
}

export function saveLanguage(language: Language, storage: Storage | null = browserStorage()): void {
  storage?.setItem(LANGUAGE_KEY, language);
}

export const i18n = i18next;

void i18next.use(initReactI18next).init({
  resources: { en: { translation: en }, es: { translation: es } },
  lng: storedLanguage(),
  fallbackLng: "en",
  interpolation: { escapeValue: false },
  returnNull: false,
});

document.documentElement.lang = i18next.language;
