/* The replay's order form and wallet (F27). An order placed at the cursor fills on the next bar the
   replay reveals, with the matcher. The wallet is the replay's own: the paper account is not touched.
   The open orders can be cancelled while the replay is open. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { useCancelReplayOrder, usePlaceReplayOrder, type ReplayView } from "../api/replay";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";
import { orderBody, orderProblem, type OrderValues } from "../replay/rules";
import { ErrorNotice } from "./ErrorNotice";

const EMPTY: OrderValues = { side: "BUY", type: "MARKET", quantity: "", price: "" };

export function ReplayOrderForm({ view, closed }: { view: ReplayView; closed: boolean }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const place = usePlaceReplayOrder(view.replay_id);
  const cancel = useCancelReplayOrder(view.replay_id);
  const [values, setValues] = useState<OrderValues>(EMPTY);
  const [problem, setProblem] = useState<string | null>(null);
  const busy = place.isPending || cancel.isPending;

  function update(patch: Partial<OrderValues>) {
    setValues((current) => ({ ...current, ...patch }));
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const found = orderProblem(values);
    if (found !== null) {
      setProblem(t(found));
      return;
    }
    setProblem(null);
    place.mutate(orderBody(values), {
      onSuccess: () => setValues((current) => ({ ...current, quantity: "", price: "" })),
    });
  }

  const money = (value: string) => formatDecimal(value, locale);

  return (
    <section className="replay-orders" aria-labelledby="replay-order-title">
      <h2 id="replay-order-title" className="panel-title">
        {t("replay.order")}
      </h2>
      <form onSubmit={onSubmit} noValidate aria-label={t("replay.orderForm")}>
        <div className="replay-order-grid">
          <label className="field">
            <span>{t("replay.side")}</span>
            <select value={values.side} onChange={(event) => update({ side: event.target.value === "SELL" ? "SELL" : "BUY" })} disabled={closed}>
              <option value="BUY">{t("replay.buy")}</option>
              <option value="SELL">{t("replay.sell")}</option>
            </select>
          </label>
          <label className="field">
            <span>{t("replay.type")}</span>
            <select value={values.type} onChange={(event) => update({ type: event.target.value === "LIMIT" ? "LIMIT" : "MARKET" })} disabled={closed}>
              <option value="MARKET">{t("replay.market")}</option>
              <option value="LIMIT">{t("replay.limit")}</option>
            </select>
          </label>
          <label className="field">
            <span>{t("replay.quantity")}</span>
            <input inputMode="decimal" autoComplete="off" value={values.quantity} onChange={(event) => update({ quantity: event.target.value })} disabled={closed} />
          </label>
          {values.type === "LIMIT" ? (
            <label className="field">
              <span>{t("replay.price")}</span>
              <input inputMode="decimal" autoComplete="off" value={values.price} onChange={(event) => update({ price: event.target.value })} disabled={closed} />
            </label>
          ) : null}
        </div>
        <p className="hint">{t("replay.fillHint")}</p>
        <button type="submit" className="submit" disabled={closed || busy}>
          {t("replay.place")}
        </button>
      </form>
      {problem !== null ? (
        <p className="notice" role="alert">
          {problem}
        </p>
      ) : null}
      {place.isSuccess && !place.isPending ? (
        <p className="notice" role="status">
          {t("replay.placed")}
        </p>
      ) : null}
      {place.error ? <ErrorNotice error={place.error} /> : null}
      {cancel.error ? <ErrorNotice error={cancel.error} /> : null}

      <table aria-label={t("replay.wallet")} className="replay-wallet">
        <thead>
          <tr>
            <th scope="col">{t("replay.asset")}</th>
            <th scope="col">{t("replay.free")}</th>
            <th scope="col">{t("replay.locked")}</th>
          </tr>
        </thead>
        <tbody>
          {view.balances.map((row) => (
            <tr key={row.asset}>
              <th scope="row">{row.asset}</th>
              <td>{money(row.free)}</td>
              <td>{money(row.locked)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <dl className="replay-figures">
        <dt>{t("replay.equity")}</dt>
        <dd>
          <output data-testid="replay-equity" data-value={view.equity ?? ""}>
            {view.equity === null ? t("replay.noEquity") : money(view.equity)}
          </output>
        </dd>
        <dt>{t("replay.fills")}</dt>
        <dd data-testid="replay-fills">{view.fills}</dd>
      </dl>

      <table aria-label={t("replay.openOrders")} className="replay-open">
        <thead>
          <tr>
            <th scope="col">{t("replay.side")}</th>
            <th scope="col">{t("replay.type")}</th>
            <th scope="col">{t("replay.quantity")}</th>
            <th scope="col">{t("replay.price")}</th>
            <th scope="col">
              <span className="sr-only">{t("replay.actions")}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {view.open_orders.length === 0 ? (
            <tr>
              <td colSpan={5}>{t("replay.noOrders")}</td>
            </tr>
          ) : (
            view.open_orders.map((order) => (
              <tr key={order.order_id}>
                <td>{order.side === "BUY" ? t("replay.buy") : t("replay.sell")}</td>
                <td>{order.type === "LIMIT" ? t("replay.limit") : t("replay.market")}</td>
                <td>{money(order.orig_qty)}</td>
                <td>{order.price === null ? "" : money(order.price)}</td>
                <td>
                  <button
                    type="button"
                    onClick={() => cancel.mutate(order.order_id)}
                    disabled={closed || busy}
                    aria-label={t("replay.cancelOrder", { id: order.order_id })}
                  >
                    {t("replay.cancel")}
                  </button>
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </section>
  );
}
