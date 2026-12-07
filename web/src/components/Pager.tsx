/* Previous and next buttons for paged tables. */
import { useTranslation } from "react-i18next";

export function Pager({
  offset,
  limit,
  total,
  onChange,
}: {
  offset: number;
  limit: number;
  total: number;
  onChange: (next: number) => void;
}) {
  const { t } = useTranslation();
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  return (
    <nav className="pager" aria-label={t("research.paging")}>
      <button type="button" className="ghost" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>
        {t("orders.previous")}
      </button>
      <span className="hint">{t("research.pageOf", { page, pages })}</span>
      <button
        type="button"
        className="ghost"
        disabled={offset + limit >= total}
        onClick={() => onChange(offset + limit)}
      >
        {t("orders.next")}
      </button>
    </nav>
  );
}
