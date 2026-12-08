/* The inputs of one preset bot, in Binance's names. Each input has its help text and, when the
   backend refuses it, the error text at that input (aria-invalid, aria-describedby). */
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { MAX_COINS, MIN_COINS, type BotKind, type CoinRow } from "../../bots/fields";

interface FieldDef {
  name: string;
  type: "text" | "choice" | "bool";
  mode?: "decimal" | "numeric";
  choices?: readonly string[];
}

const DEFS: Record<BotKind, FieldDef[]> = {
  grid: [
    { name: "investment", type: "text", mode: "decimal" },
    { name: "lower_price", type: "text", mode: "decimal" },
    { name: "upper_price", type: "text", mode: "decimal" },
    { name: "grids", type: "text", mode: "numeric" },
    { name: "mode", type: "choice", choices: ["arithmetic", "geometric"] },
    { name: "trigger_price", type: "text", mode: "decimal" },
    { name: "stop_loss", type: "text", mode: "decimal" },
    { name: "take_profit", type: "text", mode: "decimal" },
    { name: "sell_base_on_stop", type: "bool" },
  ],
  dca: [
    { name: "base_order", type: "text", mode: "decimal" },
    { name: "dca_order", type: "text", mode: "decimal" },
    { name: "price_deviation", type: "text", mode: "decimal" },
    { name: "max_dca_orders", type: "text", mode: "numeric" },
    { name: "deviation_multiplier", type: "text", mode: "decimal" },
    { name: "dca_size_multiplier", type: "text", mode: "decimal" },
    { name: "take_profit", type: "text", mode: "decimal" },
    { name: "take_profit_type", type: "choice", choices: ["fixed", "trailing"] },
    { name: "trailing_pct", type: "text", mode: "decimal" },
    { name: "stop_loss", type: "text", mode: "decimal" },
    { name: "trigger_price", type: "text", mode: "decimal" },
    { name: "lower_price", type: "text", mode: "decimal" },
    { name: "upper_price", type: "text", mode: "decimal" },
    { name: "cooldown_s", type: "text", mode: "numeric" },
  ],
  rebalance: [
    { name: "quote", type: "text", mode: "decimal" },
    { name: "investment", type: "text", mode: "decimal" },
    { name: "trigger_type", type: "choice", choices: ["threshold", "time"] },
    { name: "threshold", type: "choice", choices: ["0.5", "1", "2", "5", "10", "20", "30", "50"] },
    {
      name: "interval",
      type: "choice",
      choices: ["30m", "1h", "4h", "8h", "12h", "1d", "3d", "7d", "14d", "28d"],
    },
    { name: "stop_loss", type: "text", mode: "decimal" },
    { name: "take_profit", type: "text", mode: "decimal" },
    { name: "sell_all_on_stop", type: "bool" },
  ],
};

export type Errors = Partial<Record<string, string>>;

function describedBy(id: string, help: string | undefined, error: string | undefined): string | undefined {
  const ids = [help ? `${id}-help` : "", error ? `${id}-error` : ""].filter((part) => part !== "");
  return ids.length > 0 ? ids.join(" ") : undefined;
}

function Hints({ id, help, error }: { id: string; help?: string; error?: string }) {
  return (
    <>
      {help ? (
        <small id={`${id}-help`} className="hint">
          {help}
        </small>
      ) : null}
      {error ? (
        <small id={`${id}-error`} className="field-error" role="alert">
          {error}
        </small>
      ) : null}
    </>
  );
}

function Block({ children }: { children: ReactNode }) {
  return <div className="bot-field">{children}</div>;
}

export function TextInput({
  id,
  label,
  help,
  error,
  value,
  mode = "decimal",
  type = "text",
  onChange,
}: {
  id: string;
  label: string;
  help?: string;
  error?: string;
  value: string;
  mode?: "decimal" | "numeric" | "text";
  type?: "text" | "date";
  onChange: (value: string) => void;
}) {
  return (
    <Block>
      <label className="field">
        <span>{label}</span>
        <input
          id={id}
          type={type}
          inputMode={type === "date" ? undefined : mode}
          value={value}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy(id, help, error)}
          onChange={(event) => onChange(event.target.value)}
        />
      </label>
      <Hints id={id} help={help} error={error} />
    </Block>
  );
}

export function ChoiceInput({
  id,
  label,
  help,
  error,
  value,
  options,
  onChange,
}: {
  id: string;
  label: string;
  help?: string;
  error?: string;
  value: string;
  options: readonly { id: string; text: string }[];
  onChange: (value: string) => void;
}) {
  return (
    <Block>
      <label className="field">
        <span>{label}</span>
        <select
          id={id}
          value={value}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy(id, help, error)}
          onChange={(event) => onChange(event.target.value)}
        >
          {options.map((option) => (
            <option key={option.id} value={option.id}>
              {option.text}
            </option>
          ))}
        </select>
      </label>
      <Hints id={id} help={help} error={error} />
    </Block>
  );
}

function SwitchInput({
  id,
  label,
  help,
  error,
  checked,
  onChange,
}: {
  id: string;
  label: string;
  help?: string;
  error?: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <Block>
      <label className="toggle">
        <input
          id={id}
          type="checkbox"
          checked={checked}
          aria-describedby={describedBy(id, help, error)}
          onChange={(event) => onChange(event.target.checked)}
        />
        <span>{label}</span>
      </label>
      <Hints id={id} help={help} error={error} />
    </Block>
  );
}

export function CoinsInput({
  coins,
  error,
  onChange,
}: {
  coins: CoinRow[];
  error?: string;
  onChange: (coins: CoinRow[]) => void;
}) {
  const { t } = useTranslation();
  const update = (index: number, patch: Partial<CoinRow>) =>
    onChange(coins.map((row, at) => (at === index ? { ...row, ...patch } : row)));
  return (
    <fieldset className="choice bot-coins">
      <legend>{t("bots.label.rebalance.coins")}</legend>
      <p className="hint">{t("bots.help.rebalance.coins")}</p>
      {coins.map((row, index) => (
        <div className="bot-coin-row" key={index}>
          <label className="field">
            <span>{t("bots.coins.coin", { number: index + 1 })}</span>
            <input
              value={row.coin}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? "coins-error" : undefined}
              onChange={(event) => update(index, { coin: event.target.value })}
            />
          </label>
          <label className="field">
            <span>{t("bots.coins.allocation", { number: index + 1 })}</span>
            <input
              inputMode="decimal"
              value={row.allocation}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? "coins-error" : undefined}
              onChange={(event) => update(index, { allocation: event.target.value })}
            />
          </label>
          <button
            type="button"
            className="ghost"
            disabled={coins.length <= MIN_COINS}
            aria-label={t("bots.coins.remove", { number: index + 1 })}
            onClick={() => onChange(coins.filter((_, at) => at !== index))}
          >
            {t("bots.coins.removeText")}
          </button>
        </div>
      ))}
      <button
        type="button"
        className="ghost"
        disabled={coins.length >= MAX_COINS}
        onClick={() => onChange([...coins, { coin: "", allocation: "0" }])}
      >
        {t("bots.coins.add")}
      </button>
      {error ? (
        <small id="coins-error" className="field-error" role="alert">
          {error}
        </small>
      ) : null}
    </fieldset>
  );
}

function optionText(name: string, choice: string, t: (key: string) => string): string {
  if (name === "mode" || name === "take_profit_type" || name === "trigger_type") {
    return t(`bots.option.${name}.${choice}`);
  }
  if (name === "threshold") {
    return `${choice}%`;
  }
  return choice;
}

export function BotInputs({
  kind,
  values,
  errors,
  onChange,
}: {
  kind: BotKind;
  values: Record<string, string>;
  errors: Errors;
  onChange: (name: string, value: string) => void;
}) {
  const { t } = useTranslation();
  return (
    <>
      {DEFS[kind].map((def) => {
        const id = `bot-${kind}-${def.name}`;
        const label = t(`bots.label.${kind}.${def.name}`);
        const help = t(`bots.help.${kind}.${def.name}`);
        const error = errors[def.name];
        if (def.type === "bool") {
          return (
            <SwitchInput
              key={def.name}
              id={id}
              label={label}
              help={help}
              error={error}
              checked={values[def.name] === "true"}
              onChange={(checked) => onChange(def.name, String(checked))}
            />
          );
        }
        if (def.type === "choice") {
          const options = (def.choices ?? []).map((choice) => ({
            id: choice,
            text: optionText(def.name, choice, (key) => t(key)),
          }));
          return (
            <ChoiceInput
              key={def.name}
              id={id}
              label={label}
              help={help}
              error={error}
              value={values[def.name] ?? ""}
              options={options}
              onChange={(value) => onChange(def.name, value)}
            />
          );
        }
        return (
          <TextInput
            key={def.name}
            id={id}
            label={label}
            help={help}
            error={error}
            value={values[def.name] ?? ""}
            mode={def.mode}
            onChange={(value) => onChange(def.name, value)}
          />
        );
      })}
    </>
  );
}
