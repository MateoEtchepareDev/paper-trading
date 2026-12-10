/* Start a trade or supervisor session on the same rules as the REST and MCP routes. Only qualified
   strategy versions can be picked; the others show the reason. The backend's error shows at the
   field it names, with its hint. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";

import { ApiError } from "../../api/client";
import { useModelSettings, useQualification, useStartAgent, type AgentStart, type QualificationRow } from "../../api/agents";
import { useStrategies } from "../../api/research";
import { TIMEFRAME_OPTIONS } from "../../research/options";
import { START_FIELDS, startField, type StartField } from "../../agents/fields";
import { ErrorNotice } from "../ErrorNotice";

type Kind = (typeof KINDS)[number];
const KINDS = ["trade", "supervise"] as const;
const F: Record<StartField, StartField> = Object.fromEntries(START_FIELDS.map((f) => [f, f])) as Record<StartField, StartField>;
const LIMIT_FIELDS = ["max_position_pct", "max_order_pct", "orders_per_hour", "daily_loss_pct", "total_loss_pct"] as const;

function parseSymbols(text: string): string[] {
  return text
    .split(/[,\s]+/)
    .map((part) => part.trim().toUpperCase())
    .filter((part) => part !== "");
}

function present(text: string): string | null {
  return text.trim() === "" ? null : text.trim();
}

/* The versions of one strategy with their qualification (from the backend), as checkboxes. */
function VersionChoices({
  name,
  rows,
  chosen,
  onToggle,
}: {
  name: string;
  rows: QualificationRow[];
  chosen: string[];
  onToggle: (ref: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <fieldset className="choice">
      <legend>{name}</legend>
      {rows.map((row) => {
        const ref = `${name}@${row.version}`;
        return (
          <label key={ref} className="toggle">
            <input
              type="checkbox"
              checked={chosen.includes(ref)}
              disabled={!row.qualified}
              onChange={() => onToggle(ref)}
              aria-describedby={`why-${ref}`}
            />
            <span>{t("agents.form.version", { version: row.version })}</span>
            <small id={`why-${ref}`} className="hint">
              {/* A version that does not qualify always has a cause; "no_backtest" is the fallback. */}
              {row.qualified ? t("agents.form.qualified") : t(`agents.form.notQualified.${row.cause || "no_backtest"}`)}
            </small>
          </label>
        );
      })}
    </fieldset>
  );
}

export function AgentStartForm({ onCancel }: { onCancel?: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const model = useModelSettings();
  const strategies = useStrategies();
  const start = useStartAgent();
  const [kind, setKind] = useState<Kind>("trade");
  const [symbols, setSymbols] = useState("BTCUSDT");
  const [budget, setBudget] = useState("200");
  const [timeframe, setTimeframe] = useState("1m");
  const [driver, setDriver] = useState<"builtin" | "external">("builtin");
  const [instructions, setInstructions] = useState("");
  const [limits, setLimits] = useState<Record<(typeof LIMIT_FIELDS)[number], string>>({
    max_position_pct: "",
    max_order_pct: "",
    orders_per_hour: "",
    daily_loss_pct: "",
    total_loss_pct: "",
  });
  const [chosen, setChosen] = useState<string[]>([]);
  const [minRunHours, setMinRunHours] = useState("");
  const [maxStarts, setMaxStarts] = useState("");
  const [maxChildren, setMaxChildren] = useState("");

  const symbolList = parseSymbols(symbols);
  const qualification = useQualification(symbolList, kind === "supervise");
  const builtinReady = model.data?.builtin_ready === true;
  const apiField = start.error instanceof ApiError ? start.error.details.location : undefined;
  const failed = startField(apiField);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const limitValues: Record<string, string> = {};
    for (const field of LIMIT_FIELDS) {
      const value = present(limits[field]);
      if (value !== null) limitValues[field] = value;
    }
    const body: AgentStart = {
      market: "spot",
      kind,
      symbols: symbolList,
      quote: budget.trim(),
      timeframe,
      driver,
      instructions: present(instructions),
      limits: Object.keys(limitValues).length === 0 ? null : limitValues,
      silent_pause: true,
    };
    if (kind === "supervise") {
      body.strategies = chosen.map((ref) => {
        const [name, version] = ref.split("@");
        return { strategy: name ?? "", version: Number(version), ranges: {} };
      });
      body.min_run_hours = present(minRunHours) === null ? null : Number(minRunHours);
      body.max_starts_per_day = present(maxStarts) === null ? null : Number(maxStarts);
      body.max_children = present(maxChildren) === null ? null : Number(maxChildren);
    }
    start.mutate(body, { onSuccess: (agent) => void navigate(`/agents/${agent.agent_id}`) });
  }

  const at = (field: StartField) =>
    failed === field ? (
      <span className="field-error" role="alert">
        {t(`agents.form.hint.${field}`)}
      </span>
    ) : null;

  const toggle = (ref: string) =>
    setChosen((current) => (current.includes(ref) ? current.filter((item) => item !== ref) : [...current, ref]));

  return (
    <form className="card research-form agent-form" aria-labelledby="agent-form-title" onSubmit={submit}>
      <h2 id="agent-form-title" className="panel-title">
        {t("agents.form.title")}
      </h2>
      <fieldset className="choice">
        <legend>{t("agents.form.kind")}</legend>
        {KINDS.map((option) => (
          <label key={option} className="toggle">
            <input type="radio" name="kind" value={option} checked={kind === option} onChange={() => setKind(option)} />
            <span>{t(`agents.kind.${option}`)}</span>
          </label>
        ))}
      </fieldset>
      <label className="field">
        <span>{t("agents.form.symbols")}</span>
        <input value={symbols} onChange={(e) => setSymbols(e.target.value)} />
        {at(F.symbols)}
      </label>
      <label className="field">
        <span>{t("agents.form.budget")}</span>
        <input inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} />
        {at(F.quote)}
      </label>
      <label className="field">
        <span>{t("agents.form.timeframe")}</span>
        <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)}>
          {TIMEFRAME_OPTIONS.map((id) => (
            <option key={id} value={id}>
              {t(`timeframes.${id}`)}
            </option>
          ))}
        </select>
        {at(F.timeframe)}
      </label>
      <label className="field">
        <span>{t("agents.form.driver")}</span>
        <select value={driver} onChange={(e) => setDriver(e.target.value as "builtin" | "external")}>
          <option value="builtin" disabled={!builtinReady}>
            {t("agents.driver.builtin")}
          </option>
          <option value="external">{t("agents.driver.external")}</option>
        </select>
        {!builtinReady ? <span className="hint">{t("agents.form.noModel")}</span> : null}
        {at(F.driver)}
      </label>
      <label className="field">
        <span>{t("agents.form.instructions")}</span>
        <textarea rows={3} maxLength={2000} value={instructions} onChange={(e) => setInstructions(e.target.value)} />
        {at(F.instructions)}
      </label>
      <fieldset className="choice">
        <legend>{t("agents.form.limits")}</legend>
        <p className="hint">{t("agents.form.limitsHint")}</p>
        {LIMIT_FIELDS.map((field) => (
          <label key={field} className="field">
            <span>{t(`agents.limit.${field}`)}</span>
            <input
              inputMode="decimal"
              value={limits[field]}
              placeholder={t("agents.form.default")}
              onChange={(e) => setLimits({ ...limits, [field]: e.target.value })}
            />
            {at(field)}
          </label>
        ))}
      </fieldset>
      {kind === "supervise" ? (
        <fieldset className="choice">
          <legend>{t("agents.form.strategies")}</legend>
          {strategies.isError ? <ErrorNotice error={strategies.error} /> : null}
          {qualification.isError ? <ErrorNotice error={qualification.error} /> : null}
          {(strategies.data ?? []).map((row) => (
            <VersionChoices
              key={row.name}
              name={row.name}
              rows={(qualification.data ?? []).filter((item) => item.name === row.name)}
              chosen={chosen}
              onToggle={toggle}
            />
          ))}
          {at(F.strategies)}
          <label className="field">
            <span>{t("agents.form.minRunHours")}</span>
            <input inputMode="numeric" value={minRunHours} onChange={(e) => setMinRunHours(e.target.value)} />
            {at(F.min_run_hours)}
          </label>
          <label className="field">
            <span>{t("agents.form.maxStarts")}</span>
            <input inputMode="numeric" value={maxStarts} onChange={(e) => setMaxStarts(e.target.value)} />
            {at(F.max_starts_per_day)}
          </label>
          <label className="field">
            <span>{t("agents.form.maxChildren")}</span>
            <input inputMode="numeric" value={maxChildren} onChange={(e) => setMaxChildren(e.target.value)} />
            {at(F.max_children)}
          </label>
        </fieldset>
      ) : null}
      {start.isError && failed === null ? <ErrorNotice error={start.error} /> : null}
      <div className="form-actions">
        <button type="submit" className="submit buy" disabled={start.isPending}>
          {t("agents.form.submit")}
        </button>
        {onCancel ? (
          <button type="button" className="ghost" onClick={onCancel}>
            {t("common.cancel")}
          </button>
        ) : null}
      </div>
    </form>
  );
}
