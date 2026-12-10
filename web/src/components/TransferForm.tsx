/* Moves free funds between the spot, futures and margin wallets (F25, F28). From spot the target is
   futures or margin; from futures or margin the target is spot. The margin wallet is the cross
   account. The balances of the wallets are shown beside the form, and the backend's refusal (for
   example, more than is free) shows as its own message. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { useFuturesTransfer } from "../api/futures";
import { useMarginTransfer } from "../api/margin";
import { useWallet } from "../api/trading";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal, isDecimal, isPositive } from "../money/decimal";
import { ErrorNotice } from "./ErrorNotice";

type Wallet = "spot" | "futures" | "margin";

export function TransferForm() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const spot = useWallet("spot");
  const futures = useWallet("futures");
  const futuresTransfer = useFuturesTransfer();
  const marginTransfer = useMarginTransfer();
  const [from, setFrom] = useState<Wallet>("spot");
  const [spotTarget, setSpotTarget] = useState<"futures" | "margin">("futures");
  const [asset, setAsset] = useState("USDT");
  const [amount, setAmount] = useState("");
  const [done, setDone] = useState(false);
  const to: Wallet = from === "spot" ? spotTarget : "spot";
  const code = asset.trim().toUpperCase();
  const ok = code !== "" && isDecimal(amount) && isPositive(amount);
  const pending = futuresTransfer.isPending || marginTransfer.isPending;
  const error = futuresTransfer.error ?? marginTransfer.error;
  const freeIn = (rows: { asset: string; free: string }[] | undefined) =>
    rows?.find((row) => row.asset === code)?.free ?? "0";

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!ok) {
      return;
    }
    setDone(false);
    const onSuccess = () => {
      setAmount("");
      setDone(true);
    };
    if (from === "margin" || to === "margin") {
      marginTransfer.mutate({ asset: code, amount, mode: "CROSS", to_margin: to === "margin" }, { onSuccess });
      return;
    }
    futuresTransfer.mutate({ asset: code, amount, from: from === "futures" ? "futures" : "spot", to }, { onSuccess });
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
            <select value={from} onChange={(event) => setFrom(parseWallet(event.target.value))}>
              <option value="spot">{t("wallet.spot")}</option>
              <option value="futures">{t("wallet.futures")}</option>
              <option value="margin">{t("wallet.margin")}</option>
            </select>
          </label>
          {from === "spot" ? (
            <label className="field">
              <span>{t("wallet.to")}</span>
              <select value={spotTarget} onChange={(event) => setSpotTarget(event.target.value === "margin" ? "margin" : "futures")}>
                <option value="futures">{t("wallet.futures")}</option>
                <option value="margin">{t("wallet.margin")}</option>
              </select>
            </label>
          ) : (
            <p className="transfer-to">
              {t("wallet.to")}: <strong>{t(`wallet.${to}`)}</strong>
            </p>
          )}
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
        <button type="submit" className="submit" disabled={!ok || pending}>
          {t("wallet.transferSubmit", { from: t(`wallet.${from}`), to: t(`wallet.${to}`) })}
        </button>
      </form>
      {done ? (
        <p className="notice" role="status">
          {t("wallet.transferDone")}
        </p>
      ) : null}
      {error ? <ErrorNotice error={error} /> : null}
    </section>
  );
}

function parseWallet(value: string): Wallet {
  if (value === "futures" || value === "margin") {
    return value;
  }
  return "spot";
}
