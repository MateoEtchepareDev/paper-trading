/* The futures account controls for this symbol (F25): leverage, margin mode, position mode and
   the trigger price type. The selects send their change at once; leverage has its own apply. The
   backend refuses a margin or position mode change while a position or an order is open, and its
   message (Binance's wording) is shown here. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useSetFuturesLive, type LiveFutures } from "../api/futures";
import { ApiError } from "../api/client";
import { leverageProblem } from "../trading/futures";
import { ErrorNotice } from "./ErrorNotice";

export function FuturesModes({ symbol, live }: { symbol: string; live: LiveFutures }) {
  const { t } = useTranslation();
  const setLive = useSetFuturesLive(symbol);
  const [draft, setDraft] = useState<string | null>(null);
  const leverage = draft ?? String(live.leverage);
  const cap = live.bracket_max_leverage;
  const problem = leverageProblem(leverage, cap);

  /* Binance's refusal of a margin or position mode change, worded for the field it names. */
  const refusal =
    setLive.error instanceof ApiError &&
    setLive.error.code === "mode_change_refused" &&
    (setLive.error.details.location === "margin_mode" || setLive.error.details.location === "position_mode")
      ? setLive.error.details.location
      : null;

  function applyLeverage() {
    if (problem !== null) {
      return;
    }
    setLive.mutate({ leverage: Number(leverage) }, { onSuccess: () => setDraft(null) });
  }

  return (
    <section className="futures-modes" aria-labelledby="modes-title">
      <h2 id="modes-title" className="panel-title">
        {t("futures.settings")}
      </h2>
      <form
        className="leverage-form"
        onSubmit={(event) => {
          event.preventDefault();
          applyLeverage();
        }}
        noValidate
      >
        <label className="field">
          <span>{t("futures.leverage")}</span>
          <input
            inputMode="numeric"
            autoComplete="off"
            value={leverage}
            onChange={(event) => setDraft(event.target.value)}
            aria-invalid={problem !== null}
            aria-describedby={problem !== null ? "leverage-problem" : "leverage-cap"}
          />
          <span className="unit">{t("futures.leverageUnit")}</span>
        </label>
        <button type="submit" className="ghost" disabled={problem !== null || setLive.isPending}>
          {t("futures.applyLeverage")}
        </button>
        {problem !== null ? (
          <p className="field-error" id="leverage-problem" role="alert">
            {t(problem, { max: cap })}
          </p>
        ) : (
          <p className="hint" id="leverage-cap">
            {t("futures.leverageCap", { max: cap })}
          </p>
        )}
      </form>
      <div className="mode-grid">
        <label className="field">
          <span>{t("futures.marginMode")}</span>
          <select
            value={live.margin_mode}
            disabled={setLive.isPending}
            onChange={(event) => setLive.mutate({ margin_mode: event.target.value })}
          >
            <option value="CROSS">{t("futures.cross")}</option>
            <option value="ISOLATED">{t("futures.isolated")}</option>
          </select>
        </label>
        <label className="field">
          <span>{t("futures.positionMode")}</span>
          <select
            value={live.position_mode}
            disabled={setLive.isPending}
            onChange={(event) => setLive.mutate({ position_mode: event.target.value })}
          >
            <option value="ONE_WAY">{t("futures.oneWay")}</option>
            <option value="HEDGE">{t("futures.hedge")}</option>
          </select>
        </label>
        <label className="field">
          <span>{t("futures.trigger")}</span>
          <select
            value={live.trigger_price_type}
            disabled={setLive.isPending}
            onChange={(event) => setLive.mutate({ trigger_price_type: event.target.value })}
          >
            <option value="LAST">{t("futures.lastPrice")}</option>
            <option value="MARK">{t("futures.markPrice")}</option>
          </select>
        </label>
      </div>
      {refusal !== null ? (
        <p className="notice" role="alert">
          {t(`futures.refusal.${refusal}`)}
        </p>
      ) : setLive.error ? (
        <ErrorNotice error={setLive.error} />
      ) : null}
    </section>
  );
}
