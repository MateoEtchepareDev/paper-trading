/* Untrusted text (the model's reasoning, its briefing, tool arguments) as plain text only: React
   escapes it, nothing is parsed as HTML or markdown. Long text is clamped with "show more". */
import { useState } from "react";
import { useTranslation } from "react-i18next";

export const CLAMP_CHARS = 400;

export function ClampedText({ text, lang = "und", limit = CLAMP_CHARS }: { text: string; lang?: string; limit?: number }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const long = text.length > limit;
  const shown = long && !open ? `${text.slice(0, limit)}…` : text;
  return (
    <div className="clamped">
      <p className="pre-wrap agent-text" lang={lang}>
        {shown}
      </p>
      {long ? (
        <button type="button" className="link-button" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? t("agents.showLess") : t("agents.showMore")}
        </button>
      ) : null}
    </div>
  );
}
