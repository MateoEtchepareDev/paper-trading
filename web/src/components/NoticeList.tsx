/* The notices of a run or a holdout check, each translated by its code. */
import { useTranslation } from "react-i18next";

import type { Notice } from "../api/research";
import { useLanguage } from "../i18n/useLanguage";
import { noticeText } from "../research/notices";

export function NoticeList({ notices, label }: { notices: readonly Notice[]; label: string }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  if (notices.length === 0) {
    return <p className="hint">{t("research.guard.none")}</p>;
  }
  return (
    <ul className="guard-warnings" aria-label={label}>
      {notices.map((notice, index) => (
        <li key={`${notice.code}-${index}`}>{noticeText(notice, t, locale)}</li>
      ))}
    </ul>
  );
}
