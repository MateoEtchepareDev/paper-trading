import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { alertsQuery, useIsAdmin } from "../api/queries";
import { useSetFeeSetting, useSettingsData } from "../api/trading";
import { deleteJson, postJson, putJson } from "../api/client";
import type { Settings } from "../api/types";
import { AdminButton } from "../components/AdminButton";
import { ModelSettings } from "../components/agents/ModelSettings";
import { ErrorNotice } from "../components/ErrorNotice";
import { FuturesBrackets } from "../components/FuturesBrackets";
import { LANGUAGES, type Language } from "../i18n";
import { useLanguage } from "../i18n/useLanguage";
import { isDecimal } from "../money/decimal";
import { confirmOrdersOn, saveConfirmOrders } from "../trading/prefs";
import {
  notificationsSupported,
  notificationsWanted,
  setNotificationsWanted,
} from "../live/notify";
import { useTheme } from "../theme/useTheme";
import type { Theme } from "../theme/theme";

const THEMES: readonly Theme[] = ["light", "dark"];

/* Appearance, trading, notifications, and the settings only the person changes (fees, holdout,
   attempts, the live-run limit and the webhook). The person-only controls are disabled without the
   startup-link cookie, with the reason shown. */
export function SettingsPage() {
  const { t } = useTranslation();
  const admin = useIsAdmin();
  const { theme, setTheme } = useTheme();
  const { language, setLanguage } = useLanguage();
  const settings = useSettingsData();
  const alerts = useQuery(alertsQuery());
  const client = useQueryClient();
  const setFee = useSetFeeSetting();
  const [notify, setNotify] = useState(notificationsWanted);
  const [confirmOrders, setConfirmOrders] = useState(confirmOrdersOn);
  const [holdout, setHoldout] = useState("");
  const [liveLimit, setLiveLimit] = useState("");
  const [webhook, setWebhook] = useState("");
  const supported = notificationsSupported();
  const denied = supported && Notification.permission === "denied";

  const save = useMutation({
    mutationFn: (call: () => Promise<Settings | unknown>) => call(),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["settings"] });
      void client.invalidateQueries({ queryKey: ["alerts"] });
    },
  });
  const failure = settings.error ?? save.error ?? setFee.error ?? alerts.error;

  async function toggleNotify(next: boolean): Promise<void> {
    if (next && supported) {
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        setNotificationsWanted(false);
        setNotify(false);
        return;
      }
    }
    setNotificationsWanted(next);
    setNotify(next);
  }

  function onHoldout() {
    if (admin && holdoutOk) {
      save.mutate(() => putJson<Settings>("/api/settings/holdout", { holdout_pct: Number(holdout) }), {
        onSuccess: () => setHoldout(""),
      });
    }
  }

  function onLiveLimit(event: FormEvent) {
    event.preventDefault();
    const limit = Number(liveLimit);
    if (admin && Number.isInteger(limit) && limit > 0) {
      save.mutate(() => putJson<unknown>("/api/settings/live-limit", { max_live_runs: limit }), {
        onSuccess: () => setLiveLimit(""),
      });
    }
  }

  function onWebhook(event: FormEvent) {
    event.preventDefault();
    if (admin && webhook.trim() !== "") {
      save.mutate(() => putJson<unknown>("/api/settings/webhook", { url: webhook.trim() }), {
        onSuccess: () => setWebhook(""),
      });
    }
  }

  const holdoutOk = isDecimal(holdout) && Number(holdout) >= 0 && Number(holdout) < 100;
  const data = settings.data;
  const personHint = admin ? null : <p className="hint">{t("admin.required")}</p>;

  return (
    <section aria-labelledby="page-title" className="settings">
      <h1 id="page-title">{t("settings.title")}</h1>
      {failure ? <ErrorNotice error={failure} /> : null}

      <section className="card" aria-labelledby="appearance-title">
        <h2 id="appearance-title" className="panel-title">{t("settings.appearance")}</h2>
        <fieldset className="choice">
          <legend>{t("settings.theme.label")}</legend>
          {THEMES.map((option) => (
            <label key={option} className="toggle">
              <input type="radio" name="theme" checked={theme === option} onChange={() => setTheme(option)} />
              <span>{t(`theme.${option}`)}</span>
            </label>
          ))}
        </fieldset>
        <fieldset className="choice">
          <legend>{t("language.label")}</legend>
          {LANGUAGES.map((option: Language) => (
            <label key={option} className="toggle">
              <input type="radio" name="language" checked={language === option} onChange={() => setLanguage(option)} />
              <span>{t(`language.${option}`)}</span>
            </label>
          ))}
        </fieldset>
      </section>

      <section className="card" aria-labelledby="trading-title">
        <h2 id="trading-title" className="panel-title">{t("settings.trading")}</h2>
        <label className="toggle">
          <input
            type="checkbox"
            checked={confirmOrders}
            onChange={(event) => {
              saveConfirmOrders(event.target.checked);
              setConfirmOrders(event.target.checked);
            }}
          />
          <span>{t("settings.confirmOrders")}</span>
        </label>
        <p className="hint">{t("settings.confirmOrdersHint")}</p>
        <label className="toggle">
          <input
            type="checkbox"
            checked={data?.fees?.use_bnb === true}
            disabled={!admin || data === undefined || setFee.isPending}
            onChange={(event) => setFee.mutate(event.target.checked)}
          />
          <span>{t("settings.useBnb")}</span>
        </label>
        {personHint}
      </section>

      <section className="card" aria-labelledby="notify-title">
        <h2 id="notify-title" className="panel-title">{t("settings.notifications.title")}</h2>
        <label className="toggle">
          <input type="checkbox" checked={notify} disabled={!supported || denied} onChange={(event) => void toggleNotify(event.target.checked)} />
          <span>{t("settings.notifications.label")}</span>
        </label>
        <p className="hint">{t("settings.notifications.hint")}</p>
        {supported ? null : <p className="hint">{t("settings.notifications.unsupported")}</p>}
        {denied ? <p className="hint">{t("settings.notifications.denied")}</p> : null}
      </section>

      <section className="card" aria-labelledby="person-title">
        <h2 id="person-title" className="panel-title">{t("settings.person")}</h2>
        <div className="inline-form">
          <label className="field-inline">
            <span>{t("settings.holdout", { value: data?.holdout_pct ?? "-" })}</span>
            <input inputMode="decimal" value={holdout} onChange={(e) => setHoldout(e.target.value)} disabled={!admin} />
          </label>
          <AdminButton onClick={onHoldout}>{t("settings.adminAction")}</AdminButton>
        </div>
        {holdout !== "" && !holdoutOk ? <p className="field-error" role="alert">{t("settings.holdoutRange")}</p> : null}
        <button type="button" className="ghost" disabled={!admin} onClick={() => save.mutate(() => postJson<Settings>("/api/settings/attempts/reset", {}))}>
          {t("settings.resetAttempts")}
        </button>
        <form className="inline-form" onSubmit={onLiveLimit} noValidate>
          <label className="field-inline">
            <span>{t("settings.liveLimit", { value: data?.limits?.max_live_runs ?? "-" })}</span>
            <input inputMode="numeric" value={liveLimit} onChange={(e) => setLiveLimit(e.target.value)} disabled={!admin} />
          </label>
          <button type="submit" disabled={!admin || liveLimit === ""}>{t("common.save")}</button>
        </form>
        <form className="inline-form" onSubmit={onWebhook} noValidate>
          <label className="field-inline">
            <span>{t("settings.webhook")}</span>
            <input type="url" value={webhook} onChange={(e) => setWebhook(e.target.value)} disabled={!admin} autoComplete="off" />
          </label>
          <button type="submit" disabled={!admin || webhook.trim() === ""}>{t("common.save")}</button>
          <button
            type="button"
            className="ghost"
            disabled={!admin || !alerts.data?.webhook_host}
            onClick={() => save.mutate(() => deleteJson<unknown>("/api/settings/webhook"))}
          >
            {t("settings.removeWebhook")}
          </button>
        </form>
        <p className="hint">
          {alerts.data?.webhook_host
            ? t("settings.webhookHost", { host: alerts.data?.webhook_host ?? "" })
            : t("settings.noWebhook")}
        </p>
        {personHint}
      </section>
      <FuturesBrackets />
      <ModelSettings />
    </section>
  );
}
