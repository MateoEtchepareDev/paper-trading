import { useCallback } from "react";
import { useTranslation } from "react-i18next";

import { i18n, isLanguage, localeFor, saveLanguage, type Language } from "./index";

export function useLanguage(): {
  language: Language;
  locale: string;
  setLanguage: (next: Language) => void;
} {
  const { i18n: instance } = useTranslation();
  const current = instance.resolvedLanguage;
  const language: Language = isLanguage(current) ? current : "en";
  const setLanguage = useCallback((next: Language) => {
    void i18n.changeLanguage(next);
    saveLanguage(next);
    document.documentElement.lang = next;
  }, []);
  return { language, locale: localeFor(language), setLanguage };
}
