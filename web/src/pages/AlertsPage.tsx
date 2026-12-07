import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { query } from "../api/trading";
import { deleteJson, getJson, postJson, putJson } from "../api/client";
import { alertsQuery } from "../api/queries";
import type { Alert, AlertsState, FeedEvent } from "../api/types";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorNotice } from "../components/ErrorNotice";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { isDecimal, formatDecimal } from "../money/decimal";
import { EVENT_KINDS } from "../live/events";

const CONDITIONS = ["price_above", "price_below", "change_up_pct", "change_down_pct"] as const;
const SEVERITIES = ["info", "warning", "critical"] as const;
const PAGE = 30;

interface FeedPage {
  events: FeedEvent[];
  next_since_id: number;
}

/* Price alerts (create, list, delete), the notify rule, and the event feed with its filters and
   "load more" by cursor. The feed is read in ascending id order from the start, so no event is
   skipped between pages. */
export function AlertsPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const client = useQueryClient();
  const alerts = useQuery(alertsQuery());
  const state = alerts.data;
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [condition, setCondition] = useState<(typeof CONDITIONS)[number]>("price_above");
  const [value, setValue] = useState("");
  const [mode, setMode] = useState<"once" | "repeat">("once");
  const [cooldown, setCooldown] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [severityFilter, setSeverityFilter] = useState("");
  const [rule, setRule] = useState<string[] | null>(null);
  const [ruleSeverity, setRuleSeverity] = useState<string | null>(null);

  const add = useMutation({
    mutationFn: () =>
      postJson<Alert>("/api/alerts", {
        symbol: symbol.toUpperCase(),
        condition,
        value,
        mode,
        cooldown_min: mode === "repeat" && cooldown !== "" ? Number(cooldown) : null,
      }),
    onSuccess: () => {
      setValue("");
      void client.invalidateQueries({ queryKey: ["alerts"] });
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteJson<AlertsState>(`/api/alerts/${id}`),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["alerts"] }),
  });
  const saveRule = useMutation({
    mutationFn: (body: { kinds: string[]; min_severity: string }) =>
      putJson<AlertsState>("/api/alerts/notify", body),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["alerts"] }),
  });

  const feed = useInfiniteQuery({
    queryKey: ["events", kindFilter, severityFilter],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      getJson<FeedPage>(
        `/api/events${query({
          since_id: pageParam,
          limit: PAGE,
          kinds: kindFilter === "" ? null : kindFilter,
          min_severity: severityFilter === "" ? null : severityFilter,
        })}`,
      ),
    getNextPageParam: (last) => (last.events.length < PAGE ? undefined : last.next_since_id),
  });

  const events = (feed.data?.pages ?? []).flatMap((page) => page.events);
  const alertsValid = isDecimal(value) && (mode === "once" || cooldown === "" || Number(cooldown) > 0);
  const liveRule = rule ?? state?.rule.kinds ?? [];
  const liveSeverity = ruleSeverity ?? state?.rule.min_severity ?? "info";

  const alertColumns: Column<Alert>[] = [
    { key: "symbol", label: t("alerts.symbol"), sort: "text", value: (a) => a.symbol, render: (a) => a.symbol },
    { key: "condition", label: t("alerts.condition"), render: (a) => t(`alerts.conditions.${a.condition}`, { defaultValue: a.condition }) },
    { key: "value", label: t("alerts.value"), sort: "decimal", value: (a) => a.value, align: "end", render: (a) => formatDecimal(a.value, locale) },
    { key: "mode", label: t("alerts.mode"), render: (a) => t(`alerts.modes.${a.mode}`, { defaultValue: a.mode }) },
    { key: "cooldown", label: t("alerts.cooldown"), align: "end", render: (a) => (a.mode === "repeat" ? `${a.cooldown_min} min` : t("common.dash")) },
    { key: "fired", label: t("alerts.lastFired"), render: (a) => (a.last_fired === null ? t("common.dash") : formatDateTime(a.last_fired, locale)) },
    {
      key: "delete",
      label: t("alerts.delete"),
      render: (a) => (
        <button type="button" className="ghost small" aria-label={t("alerts.deleteOne", { id: a.alert_id })} onClick={() => remove.mutate(a.alert_id)}>
          {t("alerts.delete")}
        </button>
      ),
    },
  ];
  const eventColumns: Column<FeedEvent>[] = [
    { key: "time", label: t("alerts.time"), render: (e) => formatDateTime(e.time, locale) },
    { key: "kind", label: t("alerts.kind"), render: (e) => t(`events.${e.kind}`, { defaultValue: e.kind }) },
    { key: "severity", label: t("alerts.severity"), render: (e) => t(`severity.${e.severity}`, { defaultValue: e.severity }) },
    { key: "message", label: t("alerts.message"), render: (e) => e.message },
  ];

  function onCreate(event: FormEvent) {
    event.preventDefault();
    if (alertsValid) {
      add.mutate();
    }
  }

  function toggleKind(kind: string) {
    const next = liveRule.includes(kind) ? liveRule.filter((item) => item !== kind) : [...liveRule, kind];
    setRule(next);
  }

  const failure = alerts.error ?? add.error ?? remove.error ?? saveRule.error ?? feed.error;

  return (
    <section aria-labelledby="page-title" className="alerts">
      <h1 id="page-title">{t("nav.alerts")}</h1>
      {failure ? <ErrorNotice error={failure} /> : null}

      <section className="card" aria-labelledby="create-title">
        <h2 id="create-title" className="panel-title">{t("alerts.create")}</h2>
        <form className="inline-form" onSubmit={onCreate} noValidate>
          <label className="field-inline">
            <span>{t("alerts.symbol")}</span>
            <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
          </label>
          <label className="field-inline">
            <span>{t("alerts.condition")}</span>
            <select value={condition} onChange={(e) => setCondition(e.target.value as (typeof CONDITIONS)[number])}>
              {CONDITIONS.map((c) => (
                <option key={c} value={c}>{t(`alerts.conditions.${c}`)}</option>
              ))}
            </select>
          </label>
          <label className="field-inline">
            <span>{t("alerts.value")}</span>
            <input inputMode="decimal" value={value} onChange={(e) => setValue(e.target.value)} />
          </label>
          <label className="field-inline">
            <span>{t("alerts.mode")}</span>
            <select value={mode} onChange={(e) => setMode(e.target.value as "once" | "repeat")}>
              <option value="once">{t("alerts.modes.once")}</option>
              <option value="repeat">{t("alerts.modes.repeat")}</option>
            </select>
          </label>
          {mode === "repeat" ? (
            <label className="field-inline">
              <span>{t("alerts.cooldown")}</span>
              <input inputMode="numeric" value={cooldown} onChange={(e) => setCooldown(e.target.value)} />
            </label>
          ) : null}
          <button type="submit" disabled={!alertsValid || add.isPending}>
            {t("alerts.add")}
          </button>
        </form>
        {value !== "" && !isDecimal(value) ? <p className="field-error" role="alert">{t("order.notNumber")}</p> : null}
      </section>

      <DataTable caption={t("alerts.list")} columns={alertColumns} rows={state?.alerts ?? []} rowKey={(a) => a.alert_id} empty={t("alerts.empty")} />

      <section className="card" aria-labelledby="rule-title">
        <h2 id="rule-title" className="panel-title">{t("alerts.rule")}</h2>
        <p className="hint">{t("alerts.ruleHint")}</p>
        <fieldset>
          <legend className="sr-only">{t("alerts.kinds")}</legend>
          {EVENT_KINDS.map((kind) => (
            <label key={kind} className="toggle">
              <input type="checkbox" checked={liveRule.includes(kind)} onChange={() => toggleKind(kind)} />
              <span>{t(`events.${kind}`)}</span>
            </label>
          ))}
        </fieldset>
        <label className="field-inline">
          <span>{t("alerts.minSeverity")}</span>
          <select value={liveSeverity} onChange={(e) => setRuleSeverity(e.target.value)}>
            {SEVERITIES.map((s) => (
              <option key={s} value={s}>{t(`severity.${s}`)}</option>
            ))}
          </select>
        </label>
        <button type="button" onClick={() => saveRule.mutate({ kinds: liveRule, min_severity: liveSeverity })} disabled={saveRule.isPending}>
          {t("alerts.saveRule")}
        </button>
      </section>

      <section aria-labelledby="feed-title">
        <h2 id="feed-title" className="panel-title">{t("alerts.feed")}</h2>
        <form className="filters" role="search" aria-label={t("alerts.feedFilters")} onSubmit={(e) => e.preventDefault()}>
          <label className="field-inline">
            <span>{t("alerts.kind")}</span>
            <select value={kindFilter} onChange={(e) => setKindFilter(e.target.value)}>
              <option value="">{t("alerts.any")}</option>
              {EVENT_KINDS.map((kind) => (
                <option key={kind} value={kind}>{t(`events.${kind}`)}</option>
              ))}
            </select>
          </label>
          <label className="field-inline">
            <span>{t("alerts.severity")}</span>
            <select value={severityFilter} onChange={(e) => setSeverityFilter(e.target.value)}>
              <option value="">{t("alerts.any")}</option>
              {SEVERITIES.map((s) => (
                <option key={s} value={s}>{t(`severity.${s}`)}</option>
              ))}
            </select>
          </label>
        </form>
        <DataTable caption={t("alerts.feed")} columns={eventColumns} rows={events} rowKey={(e) => String(e.id)} empty={t("alerts.noEvents")} />
        {feed.hasNextPage ? (
          <button type="button" className="ghost" onClick={() => void feed.fetchNextPage()} disabled={feed.isFetchingNextPage}>
            {t("alerts.loadMore")}
          </button>
        ) : null}
      </section>
      {state?.webhook_host ? <p className="hint">{t("alerts.webhookHost", { host: state.webhook_host })}</p> : null}
    </section>
  );
}
