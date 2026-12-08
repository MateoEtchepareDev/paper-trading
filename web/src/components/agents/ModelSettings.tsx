/* The model connection (Settings, Model section). Admin only changes it; others see it read-only.
   The key is write-only: the page shows "set" or "none" and never the key. Test connection shows
   the latency and whether the model called a tool. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { useModelSettings, useSaveModel, useTestModel, type ModelSettings as ModelBody } from "../../api/agents";
import { useIsAdmin } from "../../api/queries";
import { ErrorNotice } from "../ErrorNotice";

const PROVIDERS = ["ollama", "openai_compatible", "anthropic"] as const;
/* The text and number fields of the connection, in the order the form shows them. */
const NUMBER_FIELDS = [
  { name: "base_url", label: "baseUrl", type: "url" },
  { name: "model", label: "model", type: "text" },
  { name: "context", label: "context", type: "number" },
  { name: "temperature", label: "temperature", type: "number" },
  { name: "timeout_s", label: "timeout", type: "number" },
  { name: "max_concurrent", label: "concurrency", type: "number" },
  { name: "calls_per_day", label: "callsPerDay", type: "number" },
  { name: "tokens_per_day", label: "tokensPerDay", type: "number" },
] as const;

export function ModelSettings() {
  const { t } = useTranslation();
  const admin = useIsAdmin();
  const model = useModelSettings();
  const save = useSaveModel();
  const probe = useTestModel();
  const [form, setForm] = useState<Partial<Record<keyof ModelBody, string>>>({});
  const [key, setKey] = useState("");
  const view = model.data;
  const value = (name: keyof ModelBody, fallback: string) => form[name] ?? fallback;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!admin) return;
    const body: ModelBody = {
      provider: value("provider", view?.provider ?? "ollama"),
      base_url: value("base_url", view?.base_url ?? ""),
      model: value("model", view?.model ?? ""),
      context: Number(value("context", String(view?.context ?? 16384))),
      temperature: Number(value("temperature", String(view?.temperature ?? 0.2))),
      timeout_s: Number(value("timeout_s", String(view?.timeout_s ?? 120))),
      max_concurrent: Number(value("max_concurrent", String(view?.max_concurrent ?? 1))),
      calls_per_day: Number(value("calls_per_day", String(view?.calls_per_day ?? 500))),
      tokens_per_day: Number(value("tokens_per_day", String(view?.tokens_per_day ?? 5000000))),
      builtin_enabled: form.builtin_enabled === undefined ? (view?.builtin_enabled ?? false) : form.builtin_enabled === "true",
    };
    if (key !== "") {
      body.api_key = key;
    }
    save.mutate(body, {
      onSuccess: () => {
        setKey("");
        setForm({});
      },
    });
  }

  if (model.isError) return <ErrorNotice error={model.error} />;
  if (view === undefined) return <p>{t("agents.loading")}</p>;
  const disabled = !admin;
  const field = (spec: (typeof NUMBER_FIELDS)[number]) => (
    <label className="field" key={spec.name}>
      <span>{t(`agents.model.${spec.label}`)}</span>
      <input
        type={spec.type}
        disabled={disabled}
        value={value(spec.name, String(view[spec.name] ?? ""))}
        onChange={(e) => setForm({ ...form, [spec.name]: e.target.value })}
      />
    </label>
  );

  return (
    <section className="card model-settings" aria-labelledby="model-title">
      <h2 id="model-title" className="panel-title">
        {t("agents.model.title")}
      </h2>
      {disabled ? <p className="hint">{t("agents.model.readOnly")}</p> : null}
      <form onSubmit={onSubmit} aria-label={t("agents.model.title")}>
        <label className="field">
          <span>{t("agents.model.provider")}</span>
          <select
            disabled={disabled}
            value={value("provider", view.provider ?? "ollama")}
            onChange={(e) => setForm({ ...form, provider: e.target.value })}
          >
            {PROVIDERS.map((id) => (
              <option key={id} value={id}>
                {t(`agents.model.providers.${id}`)}
              </option>
            ))}
          </select>
        </label>
        {NUMBER_FIELDS.map((spec) => field(spec))}
        <label className="field">
          <span>{t("agents.model.key")}</span>
          <input
            type="password"
            autoComplete="off"
            disabled={disabled}
            value={key}
            onChange={(e) => setKey(e.target.value)}
            aria-describedby="model-key-state"
          />
          <small id="model-key-state" className="hint">
            {view.api_key === "set" ? t("agents.model.keySet") : t("agents.model.keyNone")}
          </small>
        </label>
        <label className="toggle">
          <input
            type="checkbox"
            disabled={disabled}
            checked={form.builtin_enabled === undefined ? view.builtin_enabled : form.builtin_enabled === "true"}
            onChange={(e) => setForm({ ...form, builtin_enabled: String(e.target.checked) })}
          />
          <span>{t("agents.model.builtin")}</span>
        </label>
        {save.isError ? <ErrorNotice error={save.error} /> : null}
        <div className="form-actions">
          <button type="submit" disabled={disabled || save.isPending}>
            {t("agents.model.save")}
          </button>
          <button type="button" className="ghost" disabled={disabled || probe.isPending} onClick={() => probe.mutate()}>
            {t("agents.model.test")}
          </button>
        </div>
      </form>
      {probe.data !== undefined ? (
        <p role="status" className="notice-line">
          {probe.data.ok
            ? t("agents.model.probeOk", {
                latency: probe.data.latency_ms,
                tools: probe.data.tool_calling ? t("agents.yes") : t("agents.no"),
              })
            : t("agents.model.probeFailed", { error: probe.data.error })}
        </p>
      ) : null}
      {probe.isError ? <ErrorNotice error={probe.error} /> : null}
    </section>
  );
}
