/* The leverage brackets editor in Settings (F25): one symbol's tiers, edited by the person. The
   tables are approximate until the person saves one; the backend checks every tier and names the
   field of a refused value (tiers[i].field), which shows on that row and field. cum is derived by
   the backend and shown only. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";

import { useBrackets, useSaveBracket, type BracketTable, type BracketTierBody } from "../api/futures";
import { describeError } from "../api/errors";
import { ApiError } from "../api/client";
import { useIsAdmin } from "../api/queries";
import { bracketFieldOf, type BracketField } from "../trading/futures";
import { ErrorNotice } from "./ErrorNotice";

type Column = "floor" | "cap" | "max_leverage" | "mmr";
const COLUMNS: readonly Column[] = ["floor", "cap", "max_leverage", "mmr"];

interface DraftTier {
  floor: string;
  cap: string;
  max_leverage: string;
  mmr: string;
}

function draftOf(table: BracketTable): DraftTier[] {
  return table.tiers.map((tier) => ({
    floor: tier.floor,
    cap: tier.cap ?? "",
    max_leverage: String(tier.max_leverage),
    mmr: tier.mmr,
  }));
}

/* A whole-number leverage goes as a number; anything else goes as typed, and the backend refuses it
   at its field. Blank cap means no cap (the last tier). */
function bodyOf(rows: DraftTier[]): BracketTierBody[] {
  return rows.map((row) => ({
    floor: row.floor,
    cap: row.cap.trim() === "" ? null : row.cap,
    max_leverage: /^\d+$/.test(row.max_leverage) ? Number(row.max_leverage) : row.max_leverage,
    mmr: row.mmr,
    cum: null,
  }));
}

function emptyRow(): DraftTier {
  return { floor: "", cap: "", max_leverage: "", mmr: "" };
}

export function FuturesBrackets() {
  const { t } = useTranslation();
  const admin = useIsAdmin();
  const view = useBrackets();
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [typed, setTyped] = useState("BTCUSDT");
  const [draft, setDraft] = useState<DraftTier[] | null>(null);
  const [saved, setSaved] = useState(false);
  const save = useSaveBracket(symbol);

  if (view.isError) {
    return <ErrorNotice error={view.error} />;
  }
  const data = view.data;
  const generic: BracketTable | undefined = data?.generic ? { ...data.generic, symbol } : undefined;
  const table: BracketTable | undefined = (data?.symbols ?? []).find((row) => row.symbol === symbol) ?? generic;
  const rows = draft ?? (table ? draftOf(table) : []);
  const fieldErrors = fieldErrorsOf(save.error, t);
  const tableError = save.error instanceof ApiError && bracketFieldOf(save.error.details.location) === null ? save.error : null;

  function chooseSymbol(next: string) {
    const value = next.trim().toUpperCase();
    if (value === "") {
      return;
    }
    setSymbol(value);
    setDraft(null);
    setSaved(false);
  }

  function addTier(current: DraftTier[]) {
    const last = current[current.length - 1];
    setDraft([...current, last ? { ...last } : emptyRow()]);
  }

  function update(index: number, field: Column, value: string) {
    setSaved(false);
    setDraft(
      rows.map((row, i) => {
        if (i !== index) return row;
        const next: DraftTier = { ...row };
        next[field] = value;
        return next;
      }),
    );
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!admin || table === undefined) {
      return;
    }
    save.mutate(bodyOf(rows), {
      onSuccess: () => {
        setDraft(null);
        setSaved(true);
      },
    });
  }

  return (
    <section className="brackets" aria-labelledby="brackets-title">
      <h2 id="brackets-title" className="panel-title">
        {t("futures.brackets")}
      </h2>
      <p className="hint">{t("futures.bracketsHint")}</p>
      <div className="inline-form">
        <label className="field-inline">
          <span>{t("futures.bracketsSymbol")}</span>
          <input
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            onBlur={() => chooseSymbol(typed)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                chooseSymbol(typed);
              }
            }}
            autoComplete="off"
          />
        </label>
        {table !== undefined ? (
          <span className="badge">{table.source === "symbol" ? t("futures.ownTable") : t("futures.genericTable")}</span>
        ) : null}
        {table?.approximate ? (
          <span className="badge approximate" title={t("futures.approximateHint")}>
            {t("futures.approximate")}
          </span>
        ) : null}
      </div>
      {table?.approximate ? <p className="hint">{t("futures.approximateHint")}</p> : null}
      {view.isPending ? <p className="hint">{t("common.loading")}</p> : null}
      {tableError !== null ? <ErrorNotice error={tableError} /> : null}
      <form onSubmit={onSubmit} noValidate aria-label={t("futures.bracketsForm", { symbol })}>
        <table className="brackets-table">
          <caption className="sr-only">{t("futures.bracketsTable", { symbol })}</caption>
          <thead>
            <tr>
              <th scope="col">{t("futures.tier")}</th>
              {COLUMNS.map((column) => (
                <th scope="col" key={column}>
                  {t(`futures.bracketField.${column}`)}
                </th>
              ))}
              <th scope="col">{t("futures.bracketField.cum")}</th>
              <th scope="col">
                <span className="sr-only">{t("futures.action")}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                <th scope="row">{index + 1}</th>
                {COLUMNS.map((column) => {
                  const id = `bracket-${index}-${column}`;
                  const problem = fieldErrors.get(`${index}.${column}`);
                  return (
                    <td key={column}>
                      <input
                        id={id}
                        className="num"
                        inputMode="decimal"
                        autoComplete="off"
                        value={row[column]}
                        disabled={!admin}
                        aria-label={t("futures.bracketCell", { row: index + 1, field: t(`futures.bracketField.${column}`) })}
                        aria-invalid={problem !== undefined}
                        aria-describedby={problem !== undefined ? `${id}-error` : undefined}
                        onChange={(event) => update(index, column, event.target.value)}
                      />
                      {problem !== undefined ? (
                        <p className="field-error" id={`${id}-error`} role="alert">
                          {problem}
                        </p>
                      ) : null}
                    </td>
                  );
                })}
                <td className="num">{table?.tiers[index]?.cum ?? t("common.dash")}</td>
                <td>
                  <button
                    type="button"
                    className="ghost"
                    disabled={!admin || rows.length === 1}
                    aria-label={t("futures.removeTier", { row: index + 1 })}
                    onClick={() => setDraft(rows.filter((_, i) => i !== index))}
                  >
                    {t("futures.removeTierButton")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="inline-form">
          <button
            type="button"
            className="ghost"
            disabled={!admin || rows.length === 0}
            onClick={() => addTier(rows)}
          >
            {t("futures.addTier")}
          </button>
          <button type="submit" disabled={!admin || table === undefined || save.isPending}>
            {t("futures.saveBrackets")}
          </button>
        </div>
        {admin ? null : <p className="hint">{t("admin.required")}</p>}
        {saved ? (
          <p className="notice" role="status">
            {t("futures.bracketsSaved")}
          </p>
        ) : null}
      </form>
    </section>
  );
}

/* The field errors of a refused table, by "row.field", with the text of each. */
function fieldErrorsOf(error: unknown, t: TFunction): Map<string, string> {
  const found = new Map<string, string>();
  if (!(error instanceof ApiError)) {
    return found;
  }
  const field: BracketField | null = bracketFieldOf(error.details.location);
  if (field !== null) {
    const described = describeError(error, t);
    found.set(`${field.row}.${field.field}`, described.hint ? `${described.message} ${described.hint}` : described.message);
  }
  return found;
}
