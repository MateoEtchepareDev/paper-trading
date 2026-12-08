import i18next, { type TFunction } from "i18next";

import { ApiError } from "./client";

export interface ErrorText {
  message: string;
  hint: string | null;
}

/* The backend sends a code. The text comes from the web app's translations. The backend's hint is
   English: it is shown as is only in English; other languages show a translated hint for the code
   (errorHints.<code>) or none. Unknown codes fall back to a generic text. */
export function describeError(error: unknown, t: TFunction): ErrorText {
  if (error instanceof ApiError) {
    return {
      message: String(t([`errors.${error.code}`, "errors.unknown"])),
      hint: hintFor(error, t),
    };
  }
  return { message: String(t("errors.unknown")), hint: null };
}

function hintFor(error: ApiError, t: TFunction): string | null {
  const key = `errorHints.${error.code}`;
  const translated = String(t(key, { defaultValue: "" }));
  if (translated !== "" && translated !== key) return translated;
  const english = (i18next.language || "en").toLowerCase().startsWith("en");
  return english ? error.hint : null;
}
