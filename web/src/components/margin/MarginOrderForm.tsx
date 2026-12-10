/* A margin order (F28): a spot order on the margin account. When the free margin balance is short
   of the order, the account borrows the shortfall first (within its maximum borrowable), and the
   order is refused when it cannot. Only Limit and Market are offered, as on the margin page. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { usePlaceMarginOrder } from "../../api/margin";
import { orderProblem } from "../../margin/rules";
import { ErrorNotice } from "../ErrorNotice";

type Side = "BUY" | "SELL";
type Kind = "LIMIT" | "MARKET";

export function MarginOrderForm({ symbol }: { symbol: string }) {
  const { t } = useTranslation();
  const place = usePlaceMarginOrder();
  const [side, setSide] = useState<Side>("BUY");
  const [kind, setKind] = useState<Kind>("LIMIT");
  const [quantity, setQuantity] = useState("");
  const [price, setPrice] = useState("");
  const [done, setDone] = useState(false);
  const problem = orderProblem(kind, quantity, price);
  const ok = problem === null && symbol !== "";
  const problemText: Record<"quantity" | "price", string> = {
    quantity: t("marginPage.problemQuantity"),
    price: t("marginPage.problemPrice"),
  };

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!ok) {
      return;
    }
    setDone(false);
    place.mutate(
      { symbol, side, type: kind, quantity, ...(kind === "LIMIT" ? { price } : {}) },
      {
        onSuccess: () => {
          setQuantity("");
          setDone(true);
        },
      },
    );
  }

  return (
    <section className="margin-order" aria-labelledby="margin-order-title">
      <h2 id="margin-order-title" className="panel-title">
        {t("marginPage.order")}
      </h2>
      <form onSubmit={onSubmit} noValidate aria-label={t("marginPage.orderForm")}>
        <div className="margin-order-grid">
          <label className="field">
            <span>{t("order.side")}</span>
            <select value={side} onChange={(event) => setSide(event.target.value === "SELL" ? "SELL" : "BUY")}>
              <option value="BUY">{t("side.BUY")}</option>
              <option value="SELL">{t("side.SELL")}</option>
            </select>
          </label>
          <label className="field">
            <span>{t("order.type")}</span>
            <select value={kind} onChange={(event) => setKind(event.target.value === "MARKET" ? "MARKET" : "LIMIT")}>
              <option value="LIMIT">{t("orderType.LIMIT")}</option>
              <option value="MARKET">{t("orderType.MARKET")}</option>
            </select>
          </label>
          <label className="field">
            <span>{t("order.quantity")}</span>
            <input inputMode="decimal" autoComplete="off" value={quantity} onChange={(event) => setQuantity(event.target.value)} aria-invalid={quantity !== "" && problem === "quantity"} />
          </label>
          {kind === "LIMIT" ? (
            <label className="field">
              <span>{t("order.price")}</span>
              <input inputMode="decimal" autoComplete="off" value={price} onChange={(event) => setPrice(event.target.value)} aria-invalid={price !== "" && problem === "price"} />
            </label>
          ) : null}
        </div>
        <p className="hint">{t("marginPage.autoBorrow")}</p>
        {problem !== null && (quantity !== "" || price !== "") ? <p className="hint">{problemText[problem]}</p> : null}
        <button type="submit" className="submit" disabled={!ok || place.isPending}>
          {t("marginPage.placeSubmit", { side: t(`side.${side}`), symbol })}
        </button>
      </form>
      {done ? (
        <p className="notice" role="status">
          {t("marginPage.orderDone")}
        </p>
      ) : null}
      {place.error ? <ErrorNotice error={place.error} /> : null}
    </section>
  );
}
