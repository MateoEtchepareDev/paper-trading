/* Bots (F21, F26): the preset bots in Binance's layout, one tab each (the three spot bots, the
   Futures Grid, and the TWAP and VP algo orders), and the running bots below. The forms and the
   list use the same REST routes MCP uses. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { AlgoKindName } from "../api/algos";
import { BOT_KINDS, type BotKind } from "../bots/fields";
import { AlgoForm } from "../components/bots/AlgoForm";
import { BotForm } from "../components/bots/BotForm";
import { FundingArbForm } from "../components/bots/FundingArbForm";
import { FuturesGridForm } from "../components/bots/FuturesGridForm";
import { RunningBots } from "../components/bots/RunningBots";
import { Tabs } from "../components/Tabs";

type PageKind = BotKind | "futures_grid" | "funding_arb" | AlgoKindName;

const PAGE_KINDS: readonly PageKind[] = [...BOT_KINDS, "futures_grid", "TWAP", "VP", "funding_arb"];

const LABEL_KEY: Record<PageKind, string> = {
  grid: "bots.kind.grid",
  dca: "bots.kind.dca",
  rebalance: "bots.kind.rebalance",
  futures_grid: "bots.kind.futures_grid",
  funding_arb: "bots.kind.funding_arb",
  TWAP: "bots.kind.twap",
  VP: "bots.kind.vp",
};

export function BotsPage() {
  const { t } = useTranslation();
  const [kind, setKind] = useState<PageKind>("grid");
  const items = PAGE_KINDS.map((id) => ({ id, label: t(LABEL_KEY[id]) }));
  return (
    <section aria-labelledby="page-title">
      <div className="page-head">
        <h1 id="page-title">{t("bots.title")}</h1>
      </div>
      <p className="hint">{t("bots.intro.page")}</p>
      <Tabs label={t("bots.tabs")} items={items} value={kind} onChange={setKind} panelId="bots-panel" />
      <div id="bots-panel" role="tabpanel" aria-label={t(LABEL_KEY[kind])}>
        {kind === "futures_grid" ? <FuturesGridForm /> : null}
        {kind === "funding_arb" ? <FundingArbForm /> : null}
        {kind === "TWAP" || kind === "VP" ? <AlgoForm key={kind} kind={kind} /> : null}
        {kind === "grid" || kind === "dca" || kind === "rebalance" ? <BotForm key={kind} kind={kind} /> : null}
      </div>
      <RunningBots />
    </section>
  );
}
