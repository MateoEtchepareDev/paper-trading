/* The mark price, the funding rate and the countdown to the next funding time (F25), for the
   ticker header. The countdown ticks once a second while the page is open. */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import type { FuturesMark } from "../api/futures";
import { formatDecimal } from "../money/decimal";
import { useLanguage } from "../i18n/useLanguage";

function countdownOf(nextFundingTime: number, now: number): string {
  const seconds = Math.max(0, Math.floor((nextFundingTime - now) / 1000));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  return [hours, minutes, rest].map((part) => String(part).padStart(2, "0")).join(":");
}

function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

export function FuturesMarkStats({ mark }: { mark: FuturesMark | undefined }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const now = useNow();
  const rate = mark?.funding_rate ?? null;
  return (
    <dl className="stats futures-mark">
      <div>
        <dt>{t("futures.markPrice")}</dt>
        <dd className="num">{mark?.mark ? formatDecimal(mark.mark, locale) : t("common.dash")}</dd>
      </div>
      <div>
        <dt>{t("futures.fundingRate")}</dt>
        <dd className={`num ${rate !== null && rate.startsWith("-") ? "down" : ""}`}>
          {rate === null ? t("common.dash") : t("format.percent", { value: formatDecimal(rate, locale, 4) })}
        </dd>
      </div>
      <div>
        <dt>{t("futures.nextFunding")}</dt>
        <dd className="num">
          {mark === undefined ? t("common.dash") : <time dateTime={new Date(mark.next_funding_time).toISOString()}>{countdownOf(mark.next_funding_time, now)}</time>}
        </dd>
      </div>
    </dl>
  );
}
