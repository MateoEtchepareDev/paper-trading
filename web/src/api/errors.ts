import i18next, { type TFunction } from "i18next";

import { ApiError } from "./client";

export interface ErrorText {
  message: string;
  hint: string | null;
}

/* The backend sends a code. The text comes from the web app's translations. The backend's hint is
   English: in English it is shown as is (the translated hint for the code, errorHints.<code>, when
   the backend sends none); other languages show the translated hint or none. Unknown codes fall
   back to a generic text. */
export function describeError(error: unknown, t: TFunction): ErrorText {
  if (error instanceof ApiError) {
    return {
      message: String(t([`errors.${error.code}`, "errors.unknown"])),
      hint: hintFor(error, t),
    };
  }
  return { message: String(t("errors.unknown")), hint: null };
}

/* The backend's own message (its English text), shown in English only. */
export function backendMessageOf(error: ApiError): string | null {
  return isEnglish() ? error.message : null;
}

function isEnglish(): boolean {
  return (i18next.language || "en").toLowerCase().startsWith("en");
}

function hintFor(error: ApiError, t: TFunction): string | null {
  if (isEnglish() && error.hint) return error.hint;
  const key = `errorHints.${error.code}`;
  const translated = String(t(key, { defaultValue: "" }));
  if (translated !== "" && translated !== key) return translated;
  return null;
}
