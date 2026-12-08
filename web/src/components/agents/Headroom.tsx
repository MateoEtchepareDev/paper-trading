/* Each limit with what is used, what is left and what is allowed. The person may loosen a limit
   (admin only); the change asks first and is journaled by the backend. */
import { useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";

import type { AgentRow } from "../../api/agents";
import { useLoosenLimits } from "../../api/agents";
import { headroomRows, type HeadroomRow } from "../../agents/headroom";
import { ConfirmDialog } from "../ConfirmDialog";
import { ErrorNotice } from "../ErrorNotice";

const LOOSENABLE = new Set([
  "max_position_pct",
  "max_order_pct",
  "orders_per_hour",
  "min_gap_s",
  "max_open_orders",
  "price_band_pct",
  "daily_loss_pct",
  "total_loss_pct",
]);

function unitText(row: HeadroomRow, t: TFunction, value: string | null): string {
  if (value === null || value === "") return t("agents.missing");
  if (row.unit === "percent") return `${value}%`;
  if (row.unit === "seconds") return t("agents.headroom.seconds", { value });
  return value;
}

export function Headroom({
  agent,
  openOrders,
  children,
  admin,
}: {
  agent: AgentRow;
  openOrders: number;
  children: number;
  admin: boolean;
}) {
  const { t } = useTranslation();
  const rows = headroomRows(agent, openOrders, children);
  const [editing, setEditing] = useState<HeadroomRow | null>(null);
  const [value, setValue] = useState("");
  const loosen = useLoosenLimits(agent.agent_id);

  function confirm() {
    if (editing === null) return;
    loosen.mutate(
      { [editing.key]: value.trim() },
      { onSuccess: () => setEditing(null) },
    );
  }

  return (
    <section className="card" aria-labelledby="headroom-title">
      <h2 id="headroom-title" className="panel-title">
        {t("agents.headroom.title")}
      </h2>
      {!admin ? <p className="hint">{t("agents.headroom.adminOnly")}</p> : null}
      {loosen.isError ? <ErrorNotice error={loosen.error} /> : null}
      <table className="data">
        <caption className="sr-only">{t("agents.headroom.title")}</caption>
        <thead>
          <tr>
            <th scope="col">{t("agents.headroom.limit")}</th>
            <th scope="col">{t("agents.headroom.used")}</th>
            <th scope="col">{t("agents.headroom.left")}</th>
            <th scope="col">{t("agents.headroom.allowed")}</th>
            {admin ? <th scope="col">{t("agents.headroom.change")}</th> : null}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <th scope="row">{t(`agents.limit.${row.key}`, { defaultValue: row.key })}</th>
              <td>{unitText(row, t, row.used)}</td>
              <td>{unitText(row, t, row.left)}</td>
              <td>{unitText(row, t, row.allowed)}</td>
              {admin ? (
                <td>
                  {LOOSENABLE.has(row.key) ? (
                    <button
                      type="button"
                      className="ghost small"
                      aria-label={t("agents.headroom.loosenLabel", { limit: t(`agents.limit.${row.key}`) })}
                      onClick={() => {
                        setValue(row.allowed);
                        setEditing(row);
                      }}
                    >
                      {t("agents.headroom.loosen")}
                    </button>
                  ) : null}
                </td>
              ) : null}
            </tr>
          ))}
        </tbody>
      </table>
      {editing !== null ? (
        <ConfirmDialog
          title={t("agents.headroom.confirmTitle", { limit: t(`agents.limit.${editing.key}`) })}
          confirmLabel={t("agents.headroom.confirm")}
          disabled={loosen.isPending || value.trim() === ""}
          onCancel={() => setEditing(null)}
          onConfirm={confirm}
        >
          <p>{t("agents.headroom.journaled")}</p>
          <label className="field">
            <span>{t("agents.headroom.newValue")}</span>
            <input inputMode="decimal" value={value} onChange={(e) => setValue(e.target.value)} />
          </label>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
