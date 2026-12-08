/* A supervisor's child runs, running and stopped, with links to their live pages. */
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { useAgentChildren } from "../../api/agents";
import { ErrorNotice } from "../ErrorNotice";

export function ChildrenPanel({ agentId }: { agentId: string }) {
  const { t } = useTranslation();
  const children = useAgentChildren(agentId, true);
  if (children.isError) {
    return <ErrorNotice error={children.error} />;
  }
  const rows = children.data ?? [];
  if (rows.length === 0) {
    return <p className="hint">{t("agents.children.empty")}</p>;
  }
  return (
    <table className="data">
      <caption className="sr-only">{t("agents.children.title")}</caption>
      <thead>
        <tr>
          <th scope="col">{t("agents.children.run")}</th>
          <th scope="col">{t("agents.children.status")}</th>
          <th scope="col">{t("agents.children.stopReason")}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.run_id}>
            <th scope="row">
              <Link to={`/live/${encodeURIComponent(row.run_id)}`}>{row.label}</Link>
            </th>
            <td>{t(`research.live.statuses.${row.status}`, { defaultValue: row.status })}</td>
            <td>{row.stop_reason ?? t("agents.missing")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
