/* The bar magnifier of a run (F23): whether it was on, and how the ambiguous candles were decided:
   from the smaller candles, with the worse outcome where they were missing or still ambiguous. */
import { Fragment } from "react";
import { useTranslation } from "react-i18next";

import type { Metrics } from "../api/research";
import { useLanguage } from "../i18n/useLanguage";
import { metricText, type Unit } from "../research/format";

const COUNT: Unit = "count";
const KEYS = ["ambiguous", "resolved", "missing", "still"] as const;

export function MagnifierPanel({ metrics, enabled }: { metrics: Metrics; enabled: boolean }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const missing = t("research.missing");
  const counts: Record<(typeof KEYS)[number], number | null | undefined> = {
    ambiguous: metrics.ambiguous_candles,
    resolved: metrics.magnifier_resolved,
    missing: metrics.magnifier_missing,
    still: metrics.magnifier_still_ambiguous,
  };
  return (
    <section className="card guard-panel" aria-labelledby="magnifier-title">
      <h2 id="magnifier-title" className="panel-title">
        {t("research.magnifier.title")}
      </h2>
      <p className="hint">{enabled ? t("research.magnifier.on") : t("research.magnifier.off")}</p>
      <dl className="guard-facts">
        {KEYS.map((key) => (
          <Fragment key={key}>
            <dt>{t(`research.magnifier.${key}`)}</dt>
            <dd>{metricText(counts[key] ?? null, COUNT, locale, missing)}</dd>
          </Fragment>
        ))}
      </dl>
    </section>
  );
}
