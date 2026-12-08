/* Bots (F21): the three preset bots in Binance's layout, one tab each, and the running bots below.
   The forms and the list use the same REST routes MCP uses. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { BOT_KINDS, type BotKind } from "../bots/fields";
import { BotForm } from "../components/bots/BotForm";
import { RunningBots } from "../components/bots/RunningBots";
import { Tabs } from "../components/Tabs";

export function BotsPage() {
  const { t } = useTranslation();
  const [kind, setKind] = useState<BotKind>("grid");
  const items = BOT_KINDS.map((id) => ({ id, label: t(`bots.kind.${id}`) }));
  return (
    <section aria-labelledby="page-title">
      <div className="page-head">
        <h1 id="page-title">{t("bots.title")}</h1>
      </div>
      <p className="hint">{t("bots.intro.page")}</p>
      <Tabs label={t("bots.tabs")} items={items} value={kind} onChange={setKind} panelId="bots-panel" />
      <div id="bots-panel" role="tabpanel" aria-label={t(`bots.kind.${kind}`)}>
        <BotForm key={kind} kind={kind} />
      </div>
      <RunningBots />
    </section>
  );
}
