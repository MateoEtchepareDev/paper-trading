/* The TWAP and VP algo orders (F26 B1): each with its progress (executed of the quantity), average
   price, and its sub-orders (opened from the row). A working order can be cancelled; the executed
   quantity stays. The list refreshes while the page is visible. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useAlgoOrders, useAlgoSubOrders, useCancelAlgoOrder, type AlgoOrder } from "../../api/algos";
import { decimalText } from "../../bots/numbers";
import { progressOf } from "../../bots/algo";
import { useLanguage } from "../../i18n/useLanguage";
import { ErrorNotice } from "../ErrorNotice";

export function AlgoOrders() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const list = useAlgoOrders();
  const cancel = useCancelAlgoOrder();
  const [open, setOpen] = useState<number | null>(null);

  return (
    <section className="card" aria-labelledby="algo-orders-title">
      <h2 id="algo-orders-title" className="panel-title">
        {t("algo.list.title")}
      </h2>
      {list.isError ? <ErrorNotice error={list.error} /> : null}
      {list.data === undefined || list.data.length === 0 ? (
        <p className="hint">{t("algo.list.empty")}</p>
      ) : (
        <table className="data-table">
          <caption className="sr-only">{t("algo.list.caption")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("algo.col.id")}</th>
              <th scope="col">{t("algo.col.pair")}</th>
              <th scope="col">{t("algo.col.side")}</th>
              <th scope="col">{t("algo.col.kind")}</th>
              <th scope="col">{t("algo.col.status")}</th>
              <th scope="col">{t("algo.col.progress")}</th>
              <th scope="col">{t("algo.col.average")}</th>
              <th scope="col">{t("algo.col.subOrders")}</th>
              <th scope="col">{t("algo.col.action")}</th>
            </tr>
          </thead>
          <tbody>
            {list.data.map((order) => (
              <AlgoRow
                key={order.algo_id}
                order={order}
                locale={locale}
                expanded={open === order.algo_id}
                cancelling={cancel.isPending}
                onToggle={() => setOpen(open === order.algo_id ? null : order.algo_id)}
                onCancel={() => cancel.mutate(order.algo_id)}
              />
            ))}
          </tbody>
        </table>
      )}
      {cancel.isError ? <ErrorNotice error={cancel.error} /> : null}
      {open !== null ? <SubOrders algoId={open} /> : null}
    </section>
  );
}

function AlgoRow({
  order,
  locale,
  expanded,
  cancelling,
  onToggle,
  onCancel,
}: {
  order: AlgoOrder;
  locale: string;
  expanded: boolean;
  cancelling: boolean;
  onToggle: () => void;
  onCancel: () => void;
}) {
  const { t } = useTranslation();
  const percent = Math.round(progressOf(order));
  const working = order.status === "WORKING";
  return (
    <tr>
      <td className="num">{order.algo_id}</td>
      <td>{order.symbol}</td>
      <td>{t(`side.${order.side}`)}</td>
      <td>{order.kind}</td>
      <td>{t(`algo.status.${order.status}`)}</td>
      <td>
        <progress
          max={100}
          value={percent}
          aria-label={t("algo.progressOf", { id: order.algo_id, percent })}
        />{" "}
        <span className="num">
          {decimalText(order.executed, locale, t)} / {decimalText(order.quantity, locale, t)} ({percent}%)
        </span>
      </td>
      <td className="num">{decimalText(order.average_price, locale, t)}</td>
      <td>
        <button type="button" aria-expanded={expanded} onClick={onToggle}>
          {t("algo.action.subOrders", { count: order.children.length })}
        </button>
      </td>
      <td>
        {working ? (
          <button type="button" disabled={cancelling} aria-label={t("algo.action.cancelAria", { id: order.algo_id })} onClick={onCancel}>
            {t("algo.action.cancel")}
          </button>
        ) : null}
      </td>
    </tr>
  );
}

function SubOrders({ algoId }: { algoId: number }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const subs = useAlgoSubOrders(algoId, true);
  return (
    <section aria-labelledby={`algo-sub-${algoId}-title`}>
      <h3 id={`algo-sub-${algoId}-title`}>{t("algo.sub.title", { id: algoId })}</h3>
      {subs.isError ? <ErrorNotice error={subs.error} /> : null}
      {subs.data === undefined ? (
        <p className="hint">{t("common.loading")}</p>
      ) : subs.data.length === 0 ? (
        <p className="hint">{t("algo.sub.empty")}</p>
      ) : (
        <table className="data-table">
          <thead>
            <tr>
              <th scope="col">{t("algo.col.id")}</th>
              <th scope="col">{t("algo.col.side")}</th>
              <th scope="col">{t("algo.col.status")}</th>
              <th scope="col">{t("order.price")}</th>
              <th scope="col">{t("order.quantity")}</th>
            </tr>
          </thead>
          <tbody>
            {subs.data.map((sub) => (
              <tr key={sub.order_id}>
                <td className="num">{sub.order_id}</td>
                <td>{t(`side.${sub.side}`)}</td>
                <td>{t(`status.${sub.status}`, { defaultValue: sub.status })}</td>
                <td className="num">{decimalText(sub.price, locale, t)}</td>
                <td className="num">{decimalText(sub.executed_qty, locale, t)} / {decimalText(sub.orig_qty, locale, t)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
