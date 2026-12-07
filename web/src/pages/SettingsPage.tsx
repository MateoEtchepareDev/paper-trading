import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useSettings } from "../api/queries";
import { AdminButton } from "../components/AdminButton";
import { ErrorNotice } from "../components/ErrorNotice";
import {
  notificationsSupported,
  notificationsWanted,
  setNotificationsWanted,
} from "../live/notify";

export function SettingsPage() {
  const { t } = useTranslation();
  const settings = useSettings();
  const [enabled, setEnabled] = useState(notificationsWanted);
  const supported = notificationsSupported();
  const denied = supported && Notification.permission === "denied";

  async function toggle(next: boolean): Promise<void> {
    if (next && supported) {
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        setNotificationsWanted(false);
        setEnabled(false);
        return;
      }
    }
    setNotificationsWanted(next);
    setEnabled(next);
  }

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("settings.title")}</h1>
      {settings.isError ? <ErrorNotice error={settings.error} /> : null}
      <div className="card">
        <label className="toggle">
          <input
            type="checkbox"
            checked={enabled}
            disabled={!supported || denied}
            onChange={(event) => void toggle(event.target.checked)}
          />
          <span>{t("settings.notifications.label")}</span>
        </label>
        <p className="hint">{t("settings.notifications.hint")}</p>
        {supported ? null : <p className="hint">{t("settings.notifications.unsupported")}</p>}
        {denied ? <p className="hint">{t("settings.notifications.denied")}</p> : null}
      </div>
      <AdminButton>{t("settings.adminAction")}</AdminButton>
    </section>
  );
}
