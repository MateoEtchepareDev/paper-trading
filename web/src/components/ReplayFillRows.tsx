/* The fills up to the cursor (F27): one row per fill, read from the server. Nothing after the
   cursor is listed, because the server only returns fills whose bar is revealed. */
import { useTranslation } from "react-i18next";

import type { ReplayFill } from "../api/replay";

export function ReplayFillRows({ fills, loading }: { fills: ReplayFill[]; loading: boolean }) {
  const { t } = useTranslation();
  return (
    <section aria-labelledby="replay-fill-rows-title" className="replay-fill-rows">
      <h2 id="replay-fill-rows-title">{t("replay.fillRows")}</h2>
      {fills.length === 0 ? (
        <p className="hint">{loading ? t("common.loading") : t("replay.noFills")}</p>
      ) : (
        <table aria-labelledby="replay-fill-rows-title" className="replay-fills" data-testid="replay-fill-rows">
          <thead>
            <tr>
              <th scope="col">{t("replay.fillTime")}</th>
              <th scope="col">{t("replay.fillSide")}</th>
              <th scope="col">{t("replay.fillQuantity")}</th>
              <th scope="col">{t("replay.fillPrice")}</th>
              <th scope="col">{t("replay.fillFee")}</th>
              <th scope="col">{t("replay.fillOrder")}</th>
            </tr>
          </thead>
          <tbody>
            {fills.map((fill) => (
              <tr key={fill.trade_id} data-testid="replay-fill-row" data-order-id={fill.order_id}>
                <td>{new Date(fill.time).toISOString().slice(0, 16).replace("T", " ")}</td>
                <td>{fill.side}</td>
                <td>{fill.quantity}</td>
                <td>{fill.price}</td>
                <td>
                  {fill.fee} {fill.fee_asset}
                </td>
                <td>{fill.order_id}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
