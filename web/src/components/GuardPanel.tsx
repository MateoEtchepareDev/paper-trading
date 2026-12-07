/* The overfitting guard for one run: the guard block of the report (attempts, significance, the
   interval and the holdout state) and the notices the backend raised, each translated by code. */
import { useTranslation } from "react-i18next";

import type { Guard, Notice } from "../api/research";
import { useLanguage } from "../i18n/useLanguage";
import { metricText, type Unit } from "../research/format";
import { NoticeList } from "./NoticeList";

const COUNT: Unit = "count";
const RATIO: Unit = "ratio";
const PCT: Unit = "pct";

export function GuardPanel({
  guard,
  notices,
  holdout,
}: {
  guard: Guard | null;
  notices: readonly Notice[];
  holdout: string;
}) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const missing = t("research.missing");
  return (
    <section className="card guard-panel" aria-labelledby="guard-title">
      <h2 id="guard-title" className="panel-title">
        {t("research.guard.title")}
      </h2>
      <dl className="guard-facts">
        <dt>{t("research.metrics.attempts")}</dt>
        <dd>{metricText(guard?.attempts ?? null, COUNT, locale, missing)}</dd>
        <dt>{t("research.metrics.deflated_sharpe")}</dt>
        <dd>{metricText(guard?.deflated_sharpe ?? null, RATIO, locale, missing)}</dd>
        <dt>{t("research.metrics.psr")}</dt>
        <dd>{metricText(guard?.psr ?? null, RATIO, locale, missing)}</dd>
        <dt>{t("research.metrics.t_stat")}</dt>
        <dd>{metricText(guard?.t_stat ?? null, RATIO, locale, missing)}</dd>
        <dt>{t("research.guard.interval")}</dt>
        <dd>
          {metricText(guard?.return_ci_low_pct ?? null, PCT, locale, missing)} …{" "}
          {metricText(guard?.return_ci_high_pct ?? null, PCT, locale, missing)}
        </dd>
        <dt>{t("research.guard.holdout")}</dt>
        <dd>{holdout}</dd>
      </dl>
      <NoticeList notices={notices} label={t("research.guard.warnings")} />
    </section>
  );
}
