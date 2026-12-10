/* The futures order form (F25): Buy or Sell, five order types (limit, post only, market,
   stop-limit, stop-market), quantity, price and stop, reduce-only, and the position side in hedge
   mode. Local checks use the spot filters; the backend's error shows at the field it names. The
   notional and the initial margin come from the leverage. */
import { useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../api/client";
import { backendMessageOf, describeError } from "../api/errors";
import { useFuturesAccount, usePlaceFuturesOrder } from "../api/futures";
import type { Balance, Market } from "../api/types";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal, isDecimal, multiply } from "../money/decimal";
import {
  checkFuturesOrder,
  EMPTY_FUTURES_VALUES,
  FUTURES_KINDS,
  futuresBody,
  fieldsOf,
  type FuturesField,
  type FuturesKind,
  type FuturesSide,
  type FuturesValues,
} from "../trading/futures";
import { baseOf, quoteOf } from "../trading/prefs";
import { ErrorNotice } from "./ErrorNotice";
import { Tabs } from "./Tabs";

/* The backend names the field of an error with its request name. */
const FIELD_OF_LOCATION: Record<string, FuturesField> = { price: "price", quantity: "quantity", stop: "stop" };

export interface FuturesOrderFormProps {
  symbol: string;
  market: Market;
  balances: Balance[];
  leverage: number;
  hedge: boolean;
  picked?: { price: string; seq: number } | null;
}

export function FuturesOrderForm({ symbol, market, leverage, hedge, picked = null }: FuturesOrderFormProps) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const place = usePlaceFuturesOrder();
  const account = useFuturesAccount();
  const [side, setSide] = useState<FuturesSide>("BUY");
  const [kind, setKind] = useState<FuturesKind>("LIMIT");
  const [values, setValues] = useState<FuturesValues>(EMPTY_FUTURES_VALUES);
  const [reduceOnly, setReduceOnly] = useState(false);
  const [positionSide, setPositionSide] = useState<"LONG" | "SHORT">("LONG");
  const [serverError, setServerError] = useState<ApiError | null>(null);
  const [appliedPick, setAppliedPick] = useState(0);

  /* A price picked in the book is applied once: the sequence number says which pick is new. */
  if (picked !== null && picked.seq !== appliedPick) {
    setAppliedPick(picked.seq);
    setField("price", picked.price);
  }

  const base = baseOf(symbol);
  const quote = quoteOf(symbol);
  const price = kind === "MARKET" ? (market.last_price ?? "") : values.price;
  const notional = isDecimal(price) && isDecimal(values.quantity) ? multiply(price, values.quantity) : null;
  /* An estimate: the notional over the leverage (the backend computes the exact margin). */
  const margin = notional === null || leverage < 1 ? null : String(Number(notional) / leverage);
  const problems = checkFuturesOrder(kind, values, {
    tick_size: market.tick_size,
    step_size: market.step_size,
    min_qty: market.min_qty,
    min_notional: market.min_notional,
  });
  const canSubmit = problems.size === 0 && !place.isPending;
  const shows = (field: FuturesField) => fieldsOf(kind).includes(field);
  /* A blank required field is named on its field at once: the submit stays disabled until it is
     filled, so the field is the only place that says why. */
  const shownProblem = (field: FuturesField) => problems.get(field);
  const sideLabel = side === "BUY" ? t("side.BUY") : t("side.SELL");
  const typeLabel = t(`futures.kind.${kind}`);
  const serverField = serverError?.details.location !== undefined ? FIELD_OF_LOCATION[serverError.details.location] : undefined;

  function setField(field: FuturesField, value: string) {
    setValues((current) => ({ ...current, [field]: value }));
  }

  function send() {
    place.mutate(
      futuresBody(kind, side, symbol, values, {
        reduceOnly,
        positionSide: hedge ? positionSide : "BOTH",
      }),
      {
        onSuccess: () => {
          setValues(EMPTY_FUTURES_VALUES);
          setServerError(null);
        },
        onError: (error) => setServerError(error instanceof ApiError ? error : null),
      },
    );
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!canSubmit) {
      return;
    }
    setServerError(null);
    send();
  }

  function messageFor(field: FuturesField): ReactNode {
    const local = shownProblem(field);
    if (local !== undefined) {
      /* A blank field says so without an alert, so the page's one alert is the refusal itself. */
      const required = local.key === "order.required";
      return (
        <p className="field-error" role={required ? undefined : "alert"}>
          {t(local.key, local.details)}
        </p>
      );
    }
    if (serverField === field && serverError !== null) {
      const described = describeError(serverError, t);
      const backend = backendMessageOf(serverError);
      return (
        <p className="field-error" role="alert">
          {described.message}
          {backend ? ` ${backend}` : ""}
          {described.hint ? ` ${t("errorDetails.hint")}: ${described.hint}` : ""}
        </p>
      );
    }
    return null;
  }

  function input(field: FuturesField, label: string, unit: string) {
    const invalid = shownProblem(field) !== undefined || serverField === field;
    return (
      <div key={field}>
        <label className="field">
          <span>{label}</span>
          <input
            id={`futures-${field}`}
            inputMode="decimal"
            autoComplete="off"
            value={values[field]}
            onChange={(event) => setField(field, event.target.value)}
            aria-invalid={invalid}
          />
          <span className="unit">{unit}</span>
        </label>
        {messageFor(field)}
      </div>
    );
  }

  const fieldNodes = [
    shows("stop") ? input("stop", t("futures.stopPrice"), quote) : null,
    shows("price") ? input("price", t("order.price"), quote) : null,
    shows("quantity") ? input("quantity", t("order.quantity"), base) : null,
  ];

  return (
    <section className="order-form futures-order" aria-labelledby="futures-order-title">
      <h2 id="futures-order-title" className="panel-title">
        {t("futures.order")}
      </h2>
      <div className="side-switch" role="group" aria-label={t("order.side")}>
        {(["BUY", "SELL"] as const).map((option) => (
          <button
            key={option}
            type="button"
            aria-pressed={side === option}
            className={`side ${option.toLowerCase()}${side === option ? " is-selected" : ""}`}
            onClick={() => setSide(option)}
          >
            {t(`side.${option}`)}
          </button>
        ))}
      </div>
      <Tabs
        label={t("order.type")}
        items={FUTURES_KINDS.map((id) => ({ id, label: t(`futures.kind.${id}`) }))}
        value={kind}
        onChange={(next) => {
          setKind(next);
          setServerError(null);
        }}
      />
      <form onSubmit={onSubmit} noValidate aria-label={t("futures.formLabel", { side: sideLabel, type: typeLabel })}>
        <p className="hint">
          {t("order.available")}:{" "}
          <span className="num">{account.data === undefined ? t("common.dash") : formatDecimal(account.data.available, locale)}</span> {quote}
        </p>
        {fieldNodes}
        <div className="futures-options">
          <label className="check">
            <input type="checkbox" checked={reduceOnly} onChange={(event) => setReduceOnly(event.target.checked)} />
            {t("futures.reduceOnly")}
          </label>
          {hedge ? (
            <label className="field">
              <span>{t("futures.positionSide")}</span>
              <select value={positionSide} onChange={(event) => setPositionSide(event.target.value === "SHORT" ? "SHORT" : "LONG")}>
                <option value="LONG">{t("futures.long")}</option>
                <option value="SHORT">{t("futures.short")}</option>
              </select>
            </label>
          ) : null}
        </div>
        <dl className="summary">
          <div>
            <dt>{t("futures.notional")}</dt>
            <dd className="num">{notional === null ? t("common.dash") : `${formatDecimal(notional, locale)} ${quote}`}</dd>
          </div>
          <div>
            <dt>{t("futures.initialMargin")}</dt>
            <dd className="num">{margin === null ? t("common.dash") : `${formatDecimal(margin, locale)} ${quote}`}</dd>
          </div>
        </dl>
        {serverError !== null && serverField === undefined ? <ErrorNotice error={serverError} /> : null}
        <button type="submit" className={`submit ${side.toLowerCase()}`} disabled={!canSubmit}>
          {t("futures.submit", { side: sideLabel, symbol: base })}
        </button>
      </form>
    </section>
  );
}
