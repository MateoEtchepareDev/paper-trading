/* The grid form for one saved strategy version: the base settings, then one row per declared
   parameter. A row can be swept as a list of values or as {from, to, step}. The combination count
   and the attempts it spends are shown before Start. The checks run here first; the API checks
   again, and its field errors show at the input they name (grid.fast, grid.fast[2], start...). */
import { useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router";

import { describeError } from "../../api/errors";
import { useStartSweep, type SweepBody } from "../../api/sweeps";
import { TIMEFRAME_OPTIONS } from "../../research/options";
import {
  MAX_COMBINATIONS,
  checkForm,
  combinationCount,
  dayMs,
  errorText,
  gridBody,
  issueOf,
  issuesByLocation,
  rowsFor,
  type ParamRow,
  type SweepFormValues,
} from "../../sweeps/fields";

export interface SweepPrefill {
  symbol: string;
  timeframe: string;
  start: string;
  end: string;
  initialQuote: string;
  params: Record<string, unknown>;
}

interface Props {
  strategy: string;
  version: number;
  declared: Record<string, unknown>;
  prefill: SweepPrefill;
  runLink: string | null;
}

const FIELD = { symbol: "symbol", timeframe: "timeframe", start: "start", end: "end", quote: "initial_quote", grid: "grid" } as const;
const BASE_LOCATIONS: string[] = [FIELD.symbol, FIELD.timeframe, FIELD.start, FIELD.end, FIELD.quote];
const RANGE_KEYS = ["from", "to", "step"] as const;

function anchor(location: string): string {
  return `sweep-err-${location.replace(/[^a-zA-Z0-9]+/g, "-")}`;
}

export function SweepForm({ strategy, version, declared, prefill, runLink }: Props) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const start = useStartSweep();
  const [values, setValues] = useState<SweepFormValues>(() => ({
    symbol: prefill.symbol,
    timeframe: prefill.timeframe,
    start: prefill.start,
    end: prefill.end,
    initialQuote: prefill.initialQuote,
    rows: rowsFor(declared, prefill.params),
  }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [general, setGeneral] = useState<unknown>(null);
  const count = combinationCount(values.rows);

  function patch(next: Partial<SweepFormValues>) {
    setValues((current) => ({ ...current, ...next }));
  }

  function patchRow(name: string, change: Partial<ParamRow>) {
    setValues((current) => ({
      ...current,
      rows: current.rows.map((row) => (row.name === name ? { ...row, ...change } : row)),
    }));
  }

  function patchValue(row: ParamRow, index: number, text: string) {
    patchRow(row.name, { values: row.values.map((old, i) => (i === index ? text : old)) });
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setGeneral(null);
    const issues = checkForm(values);
    setErrors(issuesByLocation(issues));
    if (issues.length > 0) return;
    const body: SweepBody = {
      symbol: values.symbol.trim().toUpperCase(),
      timeframe: values.timeframe,
      start: dayMs(values.start),
      end: dayMs(values.end),
      strategy: `${strategy}@${version}`,
      params: prefill.params,
      grid: gridBody(values.rows),
      initial_quote: Number(values.initialQuote),
      seed: 0,
    };
    start.mutate(body, {
      onSuccess: (result) => navigate(`/sweeps/${encodeURIComponent(result.sweep_id)}`),
      onError: (error) => {
        const issue = issueOf(error);
        if (issue) setErrors({ [issue.location]: issue.code });
        if (!issue || !isFormLocation(issue.location, values)) setGeneral(error);
      },
    });
  }

  const fieldError = (location: string) => {
    const code = errors[location];
    if (code === undefined) return null;
    return (
      <span className="field-error" id={anchor(location)}>
        {errorText(code, t)}
      </span>
    );
  };
  const invalid = (location: string) => (errors[location] !== undefined ? true : undefined);
  const failure = general === null ? null : describeError(general, t);
  const tooMany = count !== null && count > MAX_COMBINATIONS;

  return (
    <form className="card research-form sweep-form" aria-labelledby="sweep-form-title" onSubmit={submit} noValidate>
      <h2 id="sweep-form-title" className="panel-title">
        {strategy} <span className="hint">{String(t("research.strategies.version", { version }))}</span>
      </h2>
      <p className="hint">{String(t("sweeps.form.intro"))}</p>
      {runLink ? (
        <p>
          <Link to={runLink}>{String(t("sweeps.form.fromRun"))}</Link>
        </p>
      ) : null}

      <fieldset className="choice">
        <legend>{String(t("sweeps.form.market"))}</legend>
        <div className="field">
          <label htmlFor="sweep-symbol">{String(t("sweeps.form.symbol"))}</label>
          <input id="sweep-symbol" value={values.symbol} aria-invalid={invalid(FIELD.symbol)} aria-describedby={errors[FIELD.symbol] !== undefined ? anchor(FIELD.symbol) : undefined} onChange={(event) => patch({ symbol: event.target.value })} />
          {fieldError(FIELD.symbol)}
        </div>
        <div className="field">
          <label htmlFor="sweep-timeframe">{String(t("sweeps.form.timeframe"))}</label>
          <select id="sweep-timeframe" value={values.timeframe} aria-invalid={invalid(FIELD.timeframe)} onChange={(event) => patch({ timeframe: event.target.value })}>
            {TIMEFRAME_OPTIONS.map((option) => (
              <option key={option} value={option}>{option}</option>
            ))}
          </select>
          {fieldError(FIELD.timeframe)}
        </div>
        <div className="field">
          <label htmlFor="sweep-start">{String(t("sweeps.form.start"))}</label>
          <input id="sweep-start" type="date" value={values.start} aria-invalid={invalid(FIELD.start)} aria-describedby={errors[FIELD.start] !== undefined ? anchor(FIELD.start) : undefined} onChange={(event) => patch({ start: event.target.value })} />
          {fieldError(FIELD.start)}
        </div>
        <div className="field">
          <label htmlFor="sweep-end">{String(t("sweeps.form.end"))}</label>
          <input id="sweep-end" type="date" value={values.end} aria-invalid={invalid("end")} onChange={(event) => patch({ end: event.target.value })} />
          {fieldError(FIELD.end)}
        </div>
        <div className="field">
          <label htmlFor="sweep-quote">{String(t("sweeps.form.initialQuote"))}</label>
          <input id="sweep-quote" type="number" min="0" step="any" value={values.initialQuote} aria-invalid={invalid(FIELD.quote)} aria-describedby={errors[FIELD.quote] !== undefined ? anchor(FIELD.quote) : undefined} onChange={(event) => patch({ initialQuote: event.target.value })} />
          {fieldError(FIELD.quote)}
        </div>
      </fieldset>

      <fieldset className="choice">
        <legend>{String(t("sweeps.form.grid"))}</legend>
        <p className="hint">{String(t("sweeps.form.gridHint"))}</p>
        {values.rows.length === 0 ? <p className="hint">{String(t("sweeps.form.noParams"))}</p> : null}
        {values.rows.map((row) => (
          <ParamGrid
            key={row.name}
            row={row}
            errors={errors}
            fieldError={fieldError}
            onToggle={(enabled) => patchRow(row.name, { enabled })}
            onMode={(mode) => patchRow(row.name, { mode })}
            onRange={(change) => patchRow(row.name, change)}
            onValue={(index, text) => patchValue(row, index, text)}
            onAdd={() => patchRow(row.name, { values: [...row.values, row.kind === "bool" ? "true" : ""] })}
            onRemove={(index) => patchRow(row.name, { values: row.values.filter((_, i) => i !== index) })}
          />
        ))}
        {errors.grid !== undefined ? fieldError(FIELD.grid) : null}
        <p className={tooMany ? "field-error" : "hint"} aria-live="polite">
          {count === null
            ? String(t("sweeps.form.countUnknown"))
            : String(t("sweeps.form.count", { count, limit: MAX_COMBINATIONS }))}
        </p>
        <p className="hint">{String(t("sweeps.form.attempts"))}</p>
      </fieldset>

      {failure ? (
        <div className="notice" role="alert">
          <p>{failure.message}</p>
        </div>
      ) : null}
      <div className="toolbar">
        <button type="submit" className="submit buy" disabled={start.isPending}>
          {String(t("sweeps.form.submit"))}
        </button>
      </div>
    </form>
  );
}

function isFormLocation(location: string, values: SweepFormValues): boolean {
  if (BASE_LOCATIONS.includes(location) || location === "grid") return true;
  const match = /^grid\.([^[]+)(\[\d+\])?$/.exec(location);
  return match !== null && values.rows.some((row) => row.name === match[1]);
}

interface ParamGridProps {
  row: ParamRow;
  errors: Record<string, string>;
  fieldError: (location: string) => ReactNode;
  onToggle: (enabled: boolean) => void;
  onMode: (mode: ParamRow["mode"]) => void;
  onRange: (change: Partial<ParamRow>) => void;
  onValue: (index: number, text: string) => void;
  onAdd: () => void;
  onRemove: (index: number) => void;
}

function ParamGrid({ row, errors, fieldError, onToggle, onMode, onRange, onValue, onAdd, onRemove }: ParamGridProps) {
  const { t } = useTranslation();
  const id = `sweep-${row.name.replace(/[^a-zA-Z0-9]+/g, "-")}`;
  const location = `grid.${row.name}`;
  const numeric = row.kind === "number";
  const inputType = numeric ? "number" : "text";
  const step = "any";
  return (
    <fieldset className="sweep-param">
      <legend>
        <label>
          <input type="checkbox" checked={row.enabled} onChange={(event) => onToggle(event.target.checked)} />{" "}
          {String(t("sweeps.form.sweep", { name: row.name }))}
        </label>
      </legend>
      <span className="hint">
        {String(t(`sweeps.kind.${row.kind}`))} · {String(t("sweeps.form.default"))} {JSON.stringify(row.defaultValue)}
      </span>
      {row.enabled ? (
        <>
          <div role="radiogroup" aria-label={String(t("sweeps.form.mode", { name: row.name }))}>
            <label>
              <input type="radio" name={`${id}-mode`} checked={row.mode === "list"} onChange={() => onMode("list")} />{" "}
              {String(t("sweeps.form.modeList"))}
            </label>{" "}
            {numeric ? (
              <label>
                <input type="radio" name={`${id}-mode`} checked={row.mode === "range"} onChange={() => onMode("range")} />{" "}
                {String(t("sweeps.form.modeRange"))}
              </label>
            ) : null}
          </div>
          {row.mode === "range" ? (
            <div className="sweep-range">
              {RANGE_KEYS.map((key) => (
                <div className="field" key={key}>
                  <label htmlFor={`${id}-${key}`}>{String(t(`sweeps.form.${key}`))}</label>
                  <input
                    id={`${id}-${key}`}
                    type="number"
                    step="any"
                    value={row[key]}
                    aria-invalid={errors[location] !== undefined ? true : undefined}
                    aria-describedby={errors[location] !== undefined ? anchor(location) : undefined}
                    onChange={(event) => onRange({ [key]: event.target.value } as Partial<ParamRow>)}
                  />
                </div>
              ))}
            </div>
          ) : (
            <ol className="sweep-values">
              {row.values.map((text, index) => {
                const at = `${location}[${index}]`;
                const label = String(t("sweeps.form.value", { n: index + 1, name: row.name }));
                return (
                  <li key={index}>
                    <label htmlFor={`${id}-${index}`}>{label}</label>{" "}
                    {row.kind === "bool" ? (
                      <select id={`${id}-${index}`} value={text} aria-invalid={errors[at] !== undefined ? true : undefined} aria-describedby={errors[at] !== undefined ? anchor(at) : undefined} onChange={(event) => onValue(index, event.target.value)}>
                        <option value="true">{String(true)}</option>
                        <option value="false">{String(false)}</option>
                      </select>
                    ) : (
                      <input
                        id={`${id}-${index}`}
                        type={inputType}
                        step={step}
                        value={text}
                        aria-invalid={errors[at] !== undefined ? true : undefined}
                        aria-describedby={errors[at] !== undefined ? anchor(at) : undefined}
                        onChange={(event) => onValue(index, event.target.value)}
                      />
                    )}{" "}
                    <button type="button" onClick={() => onRemove(index)} disabled={row.values.length === 1} aria-label={String(t("sweeps.form.remove", { n: index + 1, name: row.name }))}>
                      {"−"}
                    </button>
                    {fieldError(at)}
                  </li>
                );
              })}
              <li>
                <button type="button" onClick={onAdd}>
                  {String(t("sweeps.form.addValue", { name: row.name }))}
                </button>
              </li>
            </ol>
          )}
          {fieldError(location)}
        </>
      ) : null}
    </fieldset>
  );
}
