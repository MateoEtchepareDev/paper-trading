/* Moves free funds between the spot and futures wallets (F25). The source picks the direction;
   the target is the other wallet. The balances of both wallets are shown beside the form, and the
   backend's refusal (for example, more than is free) shows as its own message. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { useFuturesTransfer } from "../api/futures";
import { useWallet } from "../api/trading";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal, isDecimal, isPositive } from "../money/decimal";
import { ErrorNotice } from "./ErrorNotice";

type Wallet = "spot" | "futures";

export function TransferForm() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const spot = useWallet("spot");
  const futures = useWallet("futures");
  const transfer = useFuturesTransfer();
  const [from, setFrom] = useState<Wallet>("spot");
  const [asset, setAsset] = useState("USDT");
  const [amount, setAmount] = useState("");
  const [done, setDone] = useState(false);
  const to: Wallet = from === "spot" ? "futures" : "spot";
  const code = asset.trim().toUpperCase();
  const ok = code !== "" && isDecimal(amount) && isPositive(amount);
  const freeIn = (rows: { asset: string; free: string }[] | undefined) =>
    rows?.find((row) => row.asset === code)?.free ?? "0";

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!ok) {
      return;
    }
    setDone(false);
    transfer.mutate(
      { asset: code, amount, from, to },
      {
        onSuccess: () => {
          setAmount("");
          setDone(true);
        },
      },
    );
  }

  return (
    <section className="transfer" aria-labelledby="transfer-title">
      <h2 id="transfer-title" className="panel-title">
        {t("wallet.transfer")}
      </h2>
      <p className="hint">
        {t("wallet.transferBalances", {
          spot: formatDecimal(freeIn(spot.data), locale),
          futures: formatDecimal(freeIn(futures.data), locale),
          asset: code,
        })}
      </p>
      <form onSubmit={onSubmit} noValidate aria-label={t("wallet.transferForm")}>
        <div className="transfer-grid">
          <label className="field">
            <span>{t("wallet.from")}</span>
            <select value={from} onChange={(event) => setFrom(event.target.value === "futures" ? "futures" : "spot")}>
              <option value="spot">{t("wallet.spot")}</option>
              <option value="futures">{t("wallet.futures")}</option>
            </select>
          </label>
          <p className="transfer-to">
            {t("wallet.to")}: <strong>{t(`wallet.${to}`)}</strong>
          </p>
          <label className="field">
            <span>{t("wallet.asset")}</span>
            <input value={asset} onChange={(event) => setAsset(event.target.value)} autoComplete="off" />
          </label>
          <label className="field">
            <span>{t("wallet.amount")}</span>
            <input
              inputMode="decimal"
              autoComplete="off"
              value={amount}
              onChange={(event) => setAmount(event.target.value)}
              aria-invalid={amount !== "" && !ok}
            />
          </label>
        </div>
        <button type="submit" className="submit" disabled={!ok || transfer.isPending}>
          {t("wallet.transferSubmit", { from: t(`wallet.${from}`), to: t(`wallet.${to}`) })}
        </button>
      </form>
      {done ? (
        <p className="notice" role="status">
          {t("wallet.transferDone")}
        </p>
      ) : null}
      {transfer.error ? <ErrorNotice error={transfer.error} /> : null}
    </section>
  );
}
