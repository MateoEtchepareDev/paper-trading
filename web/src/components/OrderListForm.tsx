/* The spot OTO and OTOCO forms (F26 A1), in Binance's layout: a working order, then the pending
   order (OTO) or the pending pair above and below the price (OTOCO). The pending fields follow the
   type chosen for each leg. The backend checks the rules and the balance, and its error shows as a
   notice. */
import { useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../api/client";
import { usePlaceOrderList } from "../api/trading";
import type { Market } from "../api/types";
import {
  emptyListValues,
  legFields,
  listBody,
  pendingQuantityOf,
  listProblems,
  OTOCO_ABOVE_TYPES,
  OTOCO_BELOW_TYPES,
  OTO_PENDING_TYPES,
  WORKING_TYPES,
  type ListKind,
  type LegValues,
  type PendingType,
  type ListValues,
  type WorkingType,
} from "../trading/lists";
import { baseOf, quoteOf } from "../trading/prefs";
import { ErrorNotice } from "./ErrorNotice";

type Side = "BUY" | "SELL";

export interface OrderListFormProps {
  side: Side;
  kind: ListKind;
  symbol: string;
  market: Market;
}

export function OrderListForm({ side, kind, symbol, market }: OrderListFormProps) {
  const { t } = useTranslation();
  const place = usePlaceOrderList();
  const [values, setValues] = useState<ListValues>(() => emptyListValues(kind));
  const [attempted, setAttempted] = useState(false);
  const [serverError, setServerError] = useState<ApiError | null>(null);
  const [placed, setPlaced] = useState(false);

  const base = baseOf(symbol);
  const quote = quoteOf(symbol);
  const problems = listProblems(kind, values);
  const pendingQuantity = pendingQuantityOf(side, values.quantity, { maker: market.maker_fee, taker: market.taker_fee }, market.step_size);
  const canSubmit = !place.isPending;
  const sideLabel = side === "BUY" ? t("side.BUY") : t("side.SELL");
  const kindLabel = t(`orderForm.${kind}`);

  function setLeg(name: "first" | "second", change: Partial<LegValues>) {
    setValues((current) => ({ ...current, [name]: { ...current[name], ...change } }));
    setPlaced(false);
  }

  function setField(field: "price" | "quantity", value: string) {
    setValues((current) => ({ ...current, [field]: value }));
    setPlaced(false);
  }

  function send() {
    place.mutate(listBody(kind, side, symbol, values, pendingQuantity), {
      onSuccess: () => {
        setValues(emptyListValues(kind));
        setAttempted(false);
        setServerError(null);
        setPlaced(true);
      },
      onError: (error) => setServerError(error instanceof ApiError ? error : null),
    });
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    setAttempted(true);
    if (problems.size > 0 || !canSubmit) {
      return;
    }
    setServerError(null);
    send();
  }

  function messageFor(name: string): ReactNode {
    const key = problems.get(name);
    if (key === undefined || !attempted) {
      return null;
    }
    return (
      <p className="field-error" role="alert">
        {t(key)}
      </p>
    );
  }

  function numberInput(id: string, label: string, unit: string, value: string, onChange: (next: string) => void, name: string) {
    return (
      <div key={id}>
        <label className="field">
          <span>{label}</span>
          <input
            id={id}
            inputMode="decimal"
            autoComplete="off"
            value={value}
            onChange={(event) => onChange(event.target.value)}
            aria-invalid={problems.has(name) && attempted}
          />
          <span className="unit">{unit}</span>
        </label>
        {messageFor(name)}
      </div>
    );
  }

  /* One pending leg: the type, then the price and stop fields that type needs. key names the leg in
     the problems (pending, above or below). */
  function leg(name: "first" | "second", key: "pending" | "above" | "below", title: string, types: readonly PendingType[]) {
    const current = values[name];
    const fields = legFields(current.type);
    const prefix = `order-list-${key}`;
    return (
      <fieldset className="choice" key={name}>
        <legend>{title}</legend>
        <label className="field">
          <span>{t("orderList.type")}</span>
          <select
            id={`${prefix}-type`}
            value={current.type}
            onChange={(event) => setLeg(name, { type: event.target.value as PendingType })}
          >
            {types.map((option) => (
              <option key={option} value={option}>
                {t(`orderType.${option}`)}
              </option>
            ))}
          </select>
        </label>
        {fields.includes("price")
          ? numberInput(`${prefix}-price`, t("order.price"), quote, current.price, (next) => setLeg(name, { price: next }), `${key}.price`)
          : null}
        {fields.includes("stop")
          ? numberInput(`${prefix}-stop`, t("order.stopPrice"), quote, current.stop, (next) => setLeg(name, { stop: next }), `${key}.stop`)
          : null}
      </fieldset>
    );
  }

  const legs =
    kind === "OTO"
      ? [leg("first", "pending", t("orderList.pending"), OTO_PENDING_TYPES)]
      : [
          leg("first", "above", t("orderList.above"), OTOCO_ABOVE_TYPES),
          leg("second", "below", t("orderList.below"), OTOCO_BELOW_TYPES),
        ];
  const working = [
    numberInput("order-list-working-price", t("order.price"), quote, values.price, (next) => setField("price", next), "working.price"),
    numberInput("order-list-quantity", t("order.quantity"), base, values.quantity, (next) => setField("quantity", next), "working.quantity"),
  ];

  return (
    <form
      onSubmit={onSubmit}
      noValidate
      aria-label={t("orderList.formLabel", { side: sideLabel, kind: kindLabel })}
    >
      <fieldset className="choice">
        <legend>{t("orderList.working")}</legend>
        <label className="field">
          <span>{t("orderList.type")}</span>
          <select
            id="order-list-working-type"
            value={values.working}
            onChange={(event) => {
              setValues((current) => ({
                ...current,
                working: WORKING_TYPES.find((id) => id === event.target.value) ?? "LIMIT",
              }));
            }}
          >
            {WORKING_TYPES.map((option: WorkingType) => (
              <option key={option} value={option}>
                {t(`orderType.${option}`)}
              </option>
            ))}
          </select>
        </label>
        {working}
      </fieldset>
      {legs}
      <p className="hint">{t("orderList.hint")}</p>
      {kind === "OTOCO" ? <p className="hint">{t("orderList.ocoHint")}</p> : null}
      {side === "BUY" && problems.size === 0 ? (
        <p className="hint">{t("orderList.pendingQuantity", { quantity: pendingQuantity, asset: base })}</p>
      ) : null}
      {serverError !== null ? <ErrorNotice error={serverError} /> : null}
      {placed ? (
        <p className="hint" role="status">
          {t("orderList.placed")}
        </p>
      ) : null}
      <button type="submit" className={`submit ${side.toLowerCase()}`} disabled={!canSubmit}>
        {t("orderList.submit", { kind: kindLabel, symbol: base })}
      </button>
    </form>
  );
}
