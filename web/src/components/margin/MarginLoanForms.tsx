/* Borrow and repay for the margin account (F28). Borrow is limited to the maximum borrowable of the
   asset; repay to the debt (principal plus interest, the interest first). The backend refuses what
   the rules do not allow, and that refusal shows as its own message. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { useBorrow, useRepay, type MarginMode, type MarginOpen, type MarginTarget } from "../../api/margin";
import { debtOf, loanProblem } from "../../margin/rules";
import { useLanguage } from "../../i18n/useLanguage";
import { formatDecimal } from "../../money/decimal";
import { ErrorNotice } from "../ErrorNotice";

function targetBody(target: MarginTarget): { mode: MarginMode; symbol?: string } {
  return target.mode === "ISOLATED" ? { mode: "ISOLATED", symbol: target.symbol } : { mode: "CROSS" };
}

export function MarginLoanForms({ target, account }: { target: MarginTarget; account: MarginOpen }) {
  return (
    <div className="margin-loans">
      <LoanForm kind="borrow" target={target} account={account} />
      <LoanForm kind="repay" target={target} account={account} />
    </div>
  );
}

function LoanForm({ kind, target, account }: { kind: "borrow" | "repay"; target: MarginTarget; account: MarginOpen }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const borrow = useBorrow();
  const repay = useRepay();
  const write = kind === "borrow" ? borrow : repay;
  const [asset, setAsset] = useState("USDT");
  const [amount, setAmount] = useState("");
  const [done, setDone] = useState(false);
  const code = asset.trim().toUpperCase();
  const limit = kind === "borrow" ? (account.max_borrowable[code] ?? null) : debtOf(account, code);
  const problem = loanProblem(kind, amount, limit);
  const ok = code !== "" && problem === null;
  const problemText: Record<"amount" | "max" | "debt", string> = {
    amount: t("marginPage.problemAmount"),
    max: t("marginPage.problemMax"),
    debt: t("marginPage.problemDebt"),
  };

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!ok) {
      return;
    }
    setDone(false);
    write.mutate(
      { asset: code, amount, ...targetBody(target) },
      {
        onSuccess: () => {
          setAmount("");
          setDone(true);
        },
      },
    );
  }

  const heading = kind === "borrow" ? t("marginPage.borrow") : t("marginPage.repay");
  const formName = kind === "borrow" ? t("marginPage.borrowForm") : t("marginPage.repayForm");
  return (
    <section className="margin-loan" aria-labelledby={`margin-${kind}-title`}>
      <h3 id={`margin-${kind}-title`} className="panel-title">
        {heading}
      </h3>
      <form onSubmit={onSubmit} noValidate aria-label={formName}>
        <label className="field">
          <span>{t("marginPage.asset")}</span>
          <input value={asset} onChange={(event) => setAsset(event.target.value)} autoComplete="off" />
        </label>
        <label className="field">
          <span>{t("marginPage.amount")}</span>
          <input
            inputMode="decimal"
            autoComplete="off"
            value={amount}
            onChange={(event) => setAmount(event.target.value)}
            aria-invalid={amount !== "" && problem !== null}
            aria-describedby={`margin-${kind}-hint`}
          />
        </label>
        <p className="hint" id={`margin-${kind}-hint`}>
          {kind === "borrow"
            ? t("marginPage.maxBorrowHint", { asset: code, max: limit === null ? t("common.dash") : formatDecimal(limit, locale) })
            : t("marginPage.debtHint", { asset: code, debt: formatDecimal(limit ?? "0", locale) })}
        </p>
        {amount !== "" && problem !== null ? <p className="hint">{problemText[problem]}</p> : null}
        <div className="margin-actions">
          {kind === "repay" ? (
            <button type="button" className="ghost" disabled={limit === null || limit === "0"} onClick={() => setAmount(limit ?? "")}>
              {t("marginPage.repayAll")}
            </button>
          ) : null}
          <button type="submit" className="submit" disabled={!ok || write.isPending}>
            {kind === "borrow" ? t("marginPage.borrowSubmit", { asset: code }) : t("marginPage.repaySubmit", { asset: code })}
          </button>
        </div>
      </form>
      {done ? (
        <p className="notice" role="status">
          {kind === "borrow" ? t("marginPage.borrowDone") : t("marginPage.repayDone")}
        </p>
      ) : null}
      {write.error ? <ErrorNotice error={write.error} /> : null}
    </section>
  );
}
