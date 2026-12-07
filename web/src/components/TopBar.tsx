import { useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";

import { useSettings } from "../api/queries";
import { useLanguage } from "../i18n/useLanguage";
import { LANGUAGES, type Language } from "../i18n";
import { useLiveStore } from "../live/context";
import { useTheme } from "../theme/useTheme";
import { formatDateTime } from "../format/format";

export function TopBar() {
  const { t } = useTranslation();
  const { theme, toggle } = useTheme();
  const { language, locale, setLanguage } = useLanguage();
  const live = useLiveStore();
  const snapshot = useSyncExternalStore(live.subscribe, live.getSnapshot);
  const admin = useSettings().data?.admin === true;
  const [invalidLink] = useState(takeInvalidAdminFlag);
  const latest = snapshot.recent[0];

  return (
    <header className="topbar">
      <div className="brand">
        <span className="logo" aria-hidden="true">
          {t("app.logo")}
        </span>
        <span className="brand-name">{t("app.name")}</span>
      </div>
      <div className="top-status" role="status" aria-label={t("top.label")}>
        <span className={`stream stream-${snapshot.state}`}>{t(`stream.${snapshot.state}`)}</span>
        {latest ? (
          <span className="latest-event">
            {t("events.latest", {
              event: `${t(`events.${latest.kind}`)} (${formatDateTime(latest.time, locale)})`,
            })}
          </span>
        ) : (
          <span className="latest-event">{t("events.none")}</span>
        )}
      </div>
      <div className="top-controls">
        <span className={admin ? "admin-state is-admin" : "admin-state"}>
          {admin ? t("admin.yes") : t("admin.no")}
        </span>
        {invalidLink && !admin ? (
          <span className="admin-invalid" role="alert">
            {t("admin.invalid")}
          </span>
        ) : null}
        <button type="button" className="ghost" onClick={toggle}>
          {t("theme.button", { theme: t(`theme.${theme}`) })}
        </button>
        <select
          className="language"
          aria-label={t("language.label")}
          value={language}
          onChange={(event) => setLanguage(event.target.value as Language)}
        >
          {LANGUAGES.map((code) => (
            <option key={code} value={code}>
              {t(`language.${code}`)}
            </option>
          ))}
        </select>
      </div>
    </header>
  );
}

/** Reads the backend's `?admin=invalid` mark once and removes it from the address bar. */
function takeInvalidAdminFlag(): boolean {
  const url = new URL(window.location.href);
  if (url.searchParams.get("admin") !== "invalid") return false;
  url.searchParams.delete("admin");
  window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
  return true;
}
