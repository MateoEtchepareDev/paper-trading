/* The spot order form: Buy or Sell, five order types and the OTO and OTOCO lists (F26), an amount
   slider over the free balance, a total and the estimated fee. Local checks match the backend's
   filters; the backend's error is shown at the field it names. The confirmation dialog appears only
   when the person turned it on. */
import { useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../api/client";
import { describeError } from "../api/errors";
import { usePlaceOrder } from "../api/trading";
import type { Balance, Fees, Market, PlaceOrderBody } from "../api/types";
import { useLanguage } from "../i18n/useLanguage";
import {
  compare,
  formatDecimal,
  isDecimal,
  isPositive,
  multiply,
  percentOf,
  quotientDownToStep,
  roundDownToStep,
} from "../money/decimal";
import { baseOf, confirmOrdersOn, quoteOf } from "../trading/prefs";
import { checkOrder, type OrderDraft } from "../trading/rules";
import { ConfirmDialog } from "./ConfirmDialog";
import { ErrorNotice } from "./ErrorNotice";
import { OrderListForm } from "./OrderListForm";
import { Tabs } from "./Tabs";
import { LIST_KINDS, type ListKind } from "../trading/lists";

type Side = "BUY" | "SELL";
type FormKind = "LIMIT" | "MARKET" | "STOP_LIMIT" | "TRAILING" | "OCO";
type TabKind = FormKind | ListKind;
type FieldKey = "price" | "quantity" | "quote" | "stop" | "takeProfit" | "trailing";

const KINDS: readonly FormKind[] = ["LIMIT", "MARKET", "STOP_LIMIT", "TRAILING", "OCO"];
const TAB_KINDS: readonly TabKind[] = [...KINDS, ...LIST_KINDS];

function isListKind(kind: TabKind): kind is ListKind {
  return kind === "OTO" || kind === "OTOCO";
}
const PERCENTS = [25, 50, 75, 100] as const;
const BNB_DISCOUNT = "0.75";

/* The backend names the field of an error with its request name; the form has its own names. */
const FIELD_OF_LOCATION: Record<string, FieldKey> = {
  price: "price",
  quantity: "quantity",
  quote: "quote",
  stop: "stop",
  take_profit: "takeProfit",
  trailing_bips: "trailing",
};

interface Values {
  price: string;
  quantity: string;
  quote: string;
  stop: string;
  takeProfit: string;
  trailing: string;
}

const EMPTY: Values = { price: "", quantity: "", quote: "", stop: "", takeProfit: "", trailing: "" };

export interface OrderFormProps {
  symbol: string;
  market: Market;
  balances: Balance[];
  fees: Fees | undefined;
  picked: { price: string; seq: number } | null;
}

/* The backend's own check: a limit buy locks price times quantity, a quote-sized market buy its
   quote amount, and a sell its base quantity. Returns the first amount above what is free. */
function shortfallOf(
  kind: FormKind,
  side: Side,
  values: Values,
  free: { base: string; quote: string },
  assets: { base: string; quote: string },
): { field: FieldKey; asset: string; required: string; free: string } | null {
  let field: FieldKey;
  let asset: string;
  let required: string | null;
  let available: string;
  if (side === "SELL") {
    field = "quantity";
    asset = assets.base;
    required = values.quantity;
    available = free.base;
  } else if (kind === "MARKET") {
    field = "quote";
    asset = assets.quote;
    required = values.quote;
    available = free.quote;
  } else if (kind === "LIMIT" || kind === "STOP_LIMIT") {
    field = "quantity";
    asset = assets.quote;
    available = free.quote;
    required =
      isDecimal(values.price) && isDecimal(values.quantity)
        ? multiply(values.price, values.quantity)
        : null;
  } else {
    return null;
  }
  if (required === null || !isDecimal(required) || !isPositive(required)) {
    return null;
  }
  return compare(required, available) === 1 ? { field, asset, required, free: available } : null;
}

function freeOf(balances: Balance[], asset: string): string {
  return balances.find((row) => row.asset === asset)?.free ?? "0";
}

/* The fields a type needs. A market buy is sized by its quote amount, not a quantity. */
function fieldsOf(kind: FormKind, side: Side): FieldKey[] {
  switch (kind) {
    case "LIMIT":
      return ["price", "quantity"];
    case "MARKET":
      return side === "BUY" ? ["quote"] : ["quantity"];
    case "STOP_LIMIT":
      return ["stop", "price", "quantity"];
    case "TRAILING":
      return ["stop", "trailing", "quantity"];
    case "OCO":
      return ["price", "stop", "takeProfit", "quantity"];
  }
}

function draftOf(kind: FormKind, values: Values): OrderDraft {
  switch (kind) {
    case "LIMIT":
      return { kind, price: values.price, quantity: values.quantity };
    case "MARKET":
      return { kind, quantity: values.quantity };
    case "STOP_LIMIT":
      return { kind: "STOP_LOSS_LIMIT", stop: values.stop, price: values.price, quantity: values.quantity };
    case "TRAILING":
      return { kind: "STOP_LOSS", stop: values.stop, quantity: values.quantity };
    case "OCO":
      return {
        kind,
        price: values.price,
        stop: values.stop,
        takeProfit: values.takeProfit,
        quantity: values.quantity,
      };
  }
}

function bodyOf(kind: FormKind, side: Side, symbol: string, values: Values): PlaceOrderBody {
  const base = { symbol, side, market: "spot", position_side: "BOTH", reduce_only: false };
  switch (kind) {
    case "LIMIT":
      return { ...base, type: "LIMIT", price: values.price, quantity: values.quantity, tif: "GTC" };
    case "MARKET":
      return side === "BUY"
        ? { ...base, type: "MARKET", quote: values.quote }
        : { ...base, type: "MARKET", quantity: values.quantity };
    case "STOP_LIMIT":
      return {
        ...base,
        type: "STOP_LOSS_LIMIT",
        stop: values.stop,
        price: values.price,
        quantity: values.quantity,
        tif: "GTC",
      };
    case "TRAILING":
      return {
        ...base,
        type: "STOP_LOSS",
        stop: values.stop,
        trailing_bips: Number(values.trailing),
        quantity: values.quantity,
      };
    case "OCO":
      return {
        ...base,
        stop: values.stop,
        price: values.price,
        take_profit: values.takeProfit,
        quantity: values.quantity,
      };
  }
}

/* The problem text for each field: a blank or malformed value first, then the local filters. */
function problemsOf(kind: FormKind, side: Side, values: Values, market: Market) {
  const found = new Map<FieldKey, { key: string; details: Record<string, string> }>();
  for (const field of fieldsOf(kind, side)) {
    const value = values[field];
    if (value === "") {
      found.set(field, { key: "order.required", details: {} });
    } else if (!isDecimal(value)) {
      found.set(field, { key: "order.notNumber", details: {} });
    } else if (field === "trailing" && !/^\d+$/.test(value)) {
      found.set(field, { key: "order.trailingInvalid", details: {} });
    }
  }
  if (found.size > 0) {
    return found;
  }
  const quoteOnly = kind === "MARKET" && side === "BUY";
  if (quoteOnly && !isPositive(values.quote)) {
    found.set("quote", { key: "order.required", details: {} });
    return found;
  }
  /* A market buy names an amount, not a quantity: the backend checks its notional. */
  if (quoteOnly) {
    return found;
  }
  const draft = draftOf(kind, values);
  const rules = {
    tick_size: market.tick_size,
    step_size: market.step_size,
    min_qty: market.min_qty,
    min_notional: market.min_notional,
  };
  for (const problem of checkOrder(draft, rules)) {

    found.set(problem.field, { key: `errors.${problem.code}`, details: problem.details });
  }
  return found;
}

export function OrderForm({ symbol, market, balances, fees, picked }: OrderFormProps) {
  const { t } = useTranslation();
  const [side, setSide] = useState<Side>("BUY");
  const [kind, setKind] = useState<TabKind>("LIMIT");
  const sideLabel = side === "BUY" ? t("side.BUY") : t("side.SELL");
  const typeLabel = t(`orderForm.${kind}`);
  return (
    <section className="order-form" aria-labelledby="order-title">
      <h2 id="order-title" className="panel-title">
        {t("order.title")}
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
        items={TAB_KINDS.map((id) => ({ id, label: t(`orderForm.${id}`) }))}
        value={kind}
        onChange={setKind}
      />
      {isListKind(kind) ? (
        <OrderListForm key={kind} side={side} kind={kind} symbol={symbol} market={market} />
      ) : (
        <SingleOrderForm
          side={side}
          kind={kind}
          symbol={symbol}
          market={market}
          balances={balances}
          fees={fees}
          picked={picked}
          label={{ side: sideLabel, type: typeLabel }}
        />
      )}
    </section>
  );
}

interface SingleProps extends OrderFormProps {
  side: Side;
  kind: FormKind;
  label: { side: string; type: string };
}

function SingleOrderForm({ symbol, market, balances, fees, picked, side, kind, label }: SingleProps) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const place = usePlaceOrder();
  const [values, setValues] = useState<Values>(EMPTY);
  const [percent, setPercent] = useState(0);
  const [percentSide, setPercentSide] = useState<Side>(side);
  const [confirming, setConfirming] = useState(false);
  const [serverError, setServerError] = useState<ApiError | null>(null);
  const [appliedPick, setAppliedPick] = useState(0);
  /* A required-field message shows once the field was touched or the form was submitted. */
  const [touched, setTouched] = useState<ReadonlySet<FieldKey>>(() => new Set<FieldKey>());
  const [attempted, setAttempted] = useState(false);

  const base = baseOf(symbol);
  const quote = quoteOf(symbol);

  /* The slider starts again at 0 when the side changes. */
  if (percentSide !== side) {
    setPercentSide(side);
    setPercent(0);
  }

  /* A price picked in the book is applied once: the sequence number says which pick is new. */
  if (picked !== null && picked.seq !== appliedPick) {
    setAppliedPick(picked.seq);
    setValues((current) => ({ ...current, price: picked.price }));
    setPercent(0);
  }

  const price = kind === "MARKET" ? (market.last_price ?? "") : values.price;
  const quantity = kind === "MARKET" && side === "BUY" ? "" : values.quantity;
  const total = isDecimal(price) && isDecimal(quantity) ? multiply(price, quantity) : null;
  /* The symbol's rates from the market; BNB pays 25 % less when the person has chosen it. */
  const bnbFactor = fees?.use_bnb === true ? BNB_DISCOUNT : null;
  const makerRate = bnbFactor === null ? market.maker_fee : multiply(market.maker_fee, bnbFactor);
  const takerRate = bnbFactor === null ? market.taker_fee : multiply(market.taker_fee, bnbFactor);
  const fee = total === null ? null : multiply(total, takerRate);

  const freeQuote = freeOf(balances, quote);
  const freeBase = freeOf(balances, base);
  const available = side === "BUY" ? freeQuote : freeBase;
  const availableAsset = side === "BUY" ? quote : base;

  const problems = problemsOf(kind, side, values, market);
  const shortfall = shortfallOf(kind, side, values, { base: freeBase, quote: freeQuote }, { base, quote });
  if (problems.size === 0 && shortfall !== null) {
    problems.set(shortfall.field, {
      key: "errors.insufficient_balance",
      details: { asset: shortfall.asset, required: shortfall.required, free: shortfall.free },
    });
  }
  const canSubmit = problems.size === 0 && !place.isPending;
  const shownFields = (field: FieldKey) => touched.has(field) || attempted;

  function setField(field: FieldKey, value: string) {
    setTouched((current) => new Set([...current, field]));
    setValues((current) => ({ ...current, [field]: value }));
    setPercent(0);
  }

  function applyPercent(next: number) {
    setPercent(next);
    setTouched((current) => new Set([...current, side === "BUY" && kind === "MARKET" ? "quote" : "quantity"]));
    if (side === "SELL") {
      const quantityAmount = roundDownToStep(percentOf(freeBase, next), market.step_size);
      setValues((current) => ({ ...current, quantity: quantityAmount }));
      return;
    }
    const spend = percentOf(freeQuote, next);
    if (kind === "MARKET") {
      setValues((current) => ({ ...current, quote: spend }));
      return;
    }
    const at = values.price;
    const amount = isDecimal(at) && isPositive(at) ? quotientDownToStep(spend, at, market.step_size) : "";
    setValues((current) => ({ ...current, quantity: amount }));
  }

  function send() {
    setConfirming(false);
    place.mutate(bodyOf(kind, side, symbol, values), {
      onSuccess: () => {
        setValues(EMPTY);
        setTouched(new Set<FieldKey>());
        setAttempted(false);
        setPercent(0);
        setServerError(null);
      },
      onError: (error) => {
        setServerError(error instanceof ApiError ? error : null);
      },
    });
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    setAttempted(true);
    if (!canSubmit) {
      return;
    }
    setServerError(null);
    if (confirmOrdersOn()) {
      setConfirming(true);
      return;
    }
    send();
  }

  const serverField =
    serverError?.details.location !== undefined ? FIELD_OF_LOCATION[serverError.details.location] : undefined;

  /* The message under a field: the local problem, else the backend's error for that field. */
  function messageFor(field: FieldKey): ReactNode {
    const local = problems.get(field);
    if (local !== undefined && (local.key !== "order.required" || shownFields(field))) {
      return (
        <p className="field-error" role="alert">
          {t(local.key, local.details)}
          {local.key === "errors.insufficient_balance"
            ? ` ${t("errorDetails.hint")}: ${t("errors.insufficient_balance_hint", local.details)}`
            : ""}
        </p>
      );
    }
    if (serverField === field && serverError !== null) {
      const described = describeError(serverError, t);
      return (
        <p className="field-error" role="alert">
          {described.message}
          {described.hint ? ` ${t("errorDetails.hint")}: ${described.hint}` : ""}
        </p>
      );
    }
    return null;
  }

  const sideLabel = label.side;
  const typeLabel = label.type;
  const shows = (field: FieldKey) => fieldsOf(kind, side).includes(field);
  const invalid = (field: FieldKey) => problems.has(field) || serverField === field;
  const priceLabel = kind === "OCO" ? t("order.limitPrice") : t("order.price");
  const stopLabel = kind === "TRAILING" ? t("order.activationPrice") : t("order.stopPrice");
  const fieldNodes = [
    shows("price") ? input("price", priceLabel, quote) : null,
    shows("stop") ? input("stop", stopLabel, quote) : null,
    shows("takeProfit") ? input("takeProfit", t("order.takeProfitPrice"), quote) : null,
    shows("trailing") ? input("trailing", t("order.trailingBips"), "bips", "numeric") : null,
    shows("quantity") ? input("quantity", t("order.quantity"), base) : null,
    shows("quote") ? input("quote", t("order.amount"), quote) : null,
  ];

  function input(field: FieldKey, label: string, unit: string, mode: "decimal" | "numeric" = "decimal") {
    return (
      <div key={field}>
        <label className="field">
          <span>{label}</span>
          <input
            id={`order-${field}`}
            inputMode={mode}
            autoComplete="off"
            value={values[field]}
            onChange={(event) => setField(field, event.target.value)}
            aria-invalid={invalid(field)}
          />
          <span className="unit">{unit}</span>
        </label>
        {messageFor(field)}
      </div>
    );
  }

  return (
    <>
      <form onSubmit={onSubmit} noValidate aria-label={t("order.formLabel", { side: sideLabel, type: typeLabel })}>
        <p className="hint">
          {t("order.available")}: <span className="num">{formatDecimal(available, locale)}</span>{" "}
          {availableAsset}
        </p>
        {fieldNodes}
        <label className="slider">
          <span>{t("order.percent", { value: percent })}</span>
          <input
            type="range"
            min={0}
            max={100}
            step={25}
            value={percent}
            onChange={(event) => {
              const next = Number(event.target.value);
              applyPercent(PERCENTS.includes(next as (typeof PERCENTS)[number]) ? next : 0);
            }}
          />
        </label>
        <dl className="summary">
          <div>
            <dt>{t("order.total")}</dt>
            <dd className="num">{total === null ? t("common.dash") : `${formatDecimal(total, locale)} ${quote}`}</dd>
          </div>
          <div>
            <dt>{t("order.fee")}</dt>
            <dd className="num">{fee === null ? t("common.dash") : `${formatDecimal(fee, locale)} ${quote}`}</dd>
          </div>
        </dl>
        <p className="hint">{t("order.rates", { maker: makerRate, taker: takerRate })}</p>
        {fees?.use_bnb ? <p className="hint">{t("order.bnbFee")}</p> : null}
        {serverError !== null && serverField === undefined ? <ErrorNotice error={serverError} /> : null}
        <button type="submit" className={`submit ${side.toLowerCase()}`} disabled={!canSubmit}>
          {t("order.submit", { side: sideLabel, symbol: base })}
        </button>
      </form>
      {confirming ? (
        <ConfirmDialog
          title={t("order.confirmTitle")}
          confirmLabel={t("order.confirm", { side: sideLabel })}
          disabled={place.isPending}
          onConfirm={send}
          onCancel={() => setConfirming(false)}
        >
          <p>
            {t("order.confirmBody", {
              side: sideLabel,
              type: typeLabel,
              symbol,
              amount: formatDecimal(quantity || values.quote, locale),
            })}
          </p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}
