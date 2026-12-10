import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { ApiError } from "../api/client";
import { describeError } from "../api/errors";
import { useIsAdmin } from "../api/queries";
import { useResetWallet, useSubWallets, useTopUp, useTotalWallet, useWallet } from "../api/trading";
import type { Balance } from "../api/types";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorNotice } from "../components/ErrorNotice";
import { LedgerPanel } from "../components/LedgerPanel";
import { PositionsTable } from "../components/PositionsTable";
import { TransferForm } from "../components/TransferForm";
import { useLanguage } from "../i18n/useLanguage";
import { add, formatDecimal, isDecimal, isPositive } from "../money/decimal";

export const RESET_WORD = "RESET";
const RESET_BALANCE = "10000";

/* The spot wallet: balances with an estimated USDT value and the total, a transfer between spot
   and futures, top-up and reset (the person only; reset asks for the word RESET), the positions
   and the ledger. */
export function WalletPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const admin = useIsAdmin();
  const balances = useWallet("spot");
  const topUp = useTopUp();
  const reset = useResetWallet();
  const [asset, setAsset] = useState("USDT");
  const [amount, setAmount] = useState("");
  const [resetOpen, setResetOpen] = useState(false);
  const [typed, setTyped] = useState("");

  const rows = balances.data ?? [];
  const totals = useTotalWallet();
  const subWallets = useSubWallets();
  const total = (totals.data ?? []).reduce<string | null>(
    (sum, row) => (row.value_usdt === null || sum === null ? sum : add(sum, row.value_usdt)),
    "0",
  );
  const amountOk = isDecimal(amount) && isPositive(amount);
  const failure = topUp.error ?? reset.error ?? balances.error;
  const topUpAsset = asset.trim().toUpperCase();

  const columns: Column<Balance>[] = [
    { key: "asset", label: t("wallet.asset"), sort: "text", value: (b) => b.asset, render: (b) => b.asset },
    { key: "free", label: t("wallet.free"), sort: "decimal", value: (b) => b.free, align: "end", render: (b) => formatDecimal(b.free, locale) },
    { key: "locked", label: t("wallet.locked"), sort: "decimal", value: (b) => b.locked, align: "end", render: (b) => formatDecimal(b.locked, locale) },
    {
      key: "value",
      label: t("wallet.value"),
      sort: "decimal",
      value: (b) => b.value_usdt ?? "0",
      align: "end",
      render: (b) => (b.value_usdt === null ? t("common.dash") : `${formatDecimal(b.value_usdt, locale)} USDT`),
    },
  ];

  function onTopUp(event: FormEvent) {
    event.preventDefault();
    if (!admin || !amountOk || topUpAsset === "") {
      return;
    }
    topUp.mutate({ asset: topUpAsset, amount }, { onSuccess: () => setAmount("") });
  }

  function confirmReset() {
    reset.mutate(
      { USDT: RESET_BALANCE },
      {
        onSuccess: () => {
          setResetOpen(false);
          setTyped("");
        },
      },
    );
  }

  return (
    <section aria-labelledby="page-title" className="wallet">
      <h1 id="page-title">{t("nav.wallet")}</h1>
      <p className="total">
        <span>{t("wallet.total")}</span>{" "}
        <strong className="num">
          {total === null ? t("common.dash") : `${formatDecimal(total, locale)} USDT`}
        </strong>
      </p>
      {failure ? <ErrorNotice error={failure} /> : null}
      <DataTable caption={t("wallet.balances")} columns={columns} rows={rows} rowKey={(b) => b.asset} empty={t("wallet.empty")} />
      <DataTable
        caption={t("wallet.totalBalances")}
        columns={columns}
        rows={totals.data ?? []}
        rowKey={(b) => b.asset}
        empty={t("wallet.empty")}
      />

      <section className="card" aria-labelledby="subwallets-title">
        <h2 id="subwallets-title" className="panel-title">
          {t("wallet.subWallets")}
        </h2>
        {(subWallets.data ?? []).length === 0 ? <p className="hint">{t("wallet.noSubWallets")}</p> : null}
        {(subWallets.data ?? []).map((sub) => (
          <div key={sub.owner} className="sub-wallet">
            <p>
              <strong>{t("wallet.subWallet", { run: sub.run_id })}</strong>{" "}
              <Link to={`/live?run=${encodeURIComponent(sub.run_id)}`}>{t("wallet.openRun")}</Link>
            </p>
            <DataTable
              caption={t("wallet.subWallet", { run: sub.run_id })}
              columns={columns}
              rows={sub.balances}
              rowKey={(b) => b.asset}
              empty={t("wallet.empty")}
            />
          </div>
        ))}
      </section>

      <section className="card" aria-labelledby="fund-title">
        <h2 id="fund-title" className="panel-title">
          {t("wallet.fund")}
        </h2>
        <form className="inline-form" onSubmit={onTopUp} noValidate>
          <label className="field-inline">
            <span>{t("wallet.asset")}</span>
            <input value={asset} onChange={(e) => setAsset(e.target.value)} disabled={!admin} />
          </label>
          <label className="field-inline">
            <span>{t("wallet.amount")}</span>
            <input inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} disabled={!admin} />
          </label>
          <button type="submit" disabled={!admin || !amountOk || topUp.isPending}>
            {t("wallet.topUp")}
          </button>
        </form>
        <button type="button" className="danger" disabled={!admin} onClick={() => setResetOpen(true)}>
          {t("wallet.reset")}
        </button>
        {admin ? null : <p className="hint">{t("admin.required")}</p>}
        {amount !== "" && !amountOk ? <p className="field-error" role="alert">{t("order.notNumber")}</p> : null}
      </section>

      {resetOpen ? (
        <ConfirmDialog
          title={t("wallet.resetTitle")}
          confirmLabel={t("wallet.resetConfirm")}
          disabled={typed !== RESET_WORD || reset.isPending}
          onConfirm={confirmReset}
          onCancel={() => {
            setResetOpen(false);
            setTyped("");
          }}
        >
          <p>{t("wallet.resetBody", { word: RESET_WORD, amount: RESET_BALANCE })}</p>
          <label className="field">
            <span>{t("wallet.typeReset", { word: RESET_WORD })}</span>
            <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </label>
          {reset.error instanceof ApiError ? <p className="hint">{describeError(reset.error, t).message}</p> : null}
        </ConfirmDialog>
      ) : null}

      <TransferForm />
      <PositionsTable />
      <LedgerPanel />
    </section>
  );
}
