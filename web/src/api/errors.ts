import type { TFunction } from "i18next";

import { ApiError } from "./client";

export interface ErrorText {
  message: string;
  hint: string | null;
}

/* The backend sends a code. The text comes from the web app's translations; the backend message
   and hint are kept as details. Unknown codes fall back to a generic text. */
export function describeError(error: unknown, t: TFunction): ErrorText {
  if (error instanceof ApiError) {
    return {
      message: String(t([`errors.${error.code}`, "errors.unknown"])),
      hint: error.hint,
    };
  }
  return { message: String(t("errors.unknown")), hint: null };
}
