/* The TWAP and VP forms (F26 B1): a side, a quantity, a duration (a VP's time limit), an optional
   limit price, and for a VP its urgency. Placing one adds it to the list below, which shows its
   progress, average price, sub-orders and cancel. The backend checks the notional, the open-order
   limits and the minute slices, and its error shows as a notice. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import type { AlgoKindName } from "../../api/algos";
import { usePlaceAlgoOrder } from "../../api/algos";
import { algoBody, algoProblems, DEFAULT_ALGO_VALUES, limitAllowed, URGENCIES, type AlgoValues } from "../../bots/algo";
import { ErrorNotice } from "../ErrorNotice";
import { ChoiceInput, TextInput } from "./BotFields";
import { AlgoOrders } from "./AlgoOrders";

export function AlgoForm({ kind }: { kind: AlgoKindName }) {
  const { t } = useTranslation();
  const place = usePlaceAlgoOrder();
  const [values, setValues] = useState<AlgoValues>({
    ...DEFAULT_ALGO_VALUES,
    kind,
    duration: kind === "TWAP" ? "3600" : "86400",
  });
  const [attempted, setAttempted] = useState(false);
  const [placed, setPlaced] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);

  const problems = algoProblems(values);
  const errorText = (name: string) => {
    const key = problems.get(name);
    return attempted && key !== undefined ? String(t(key)) : undefined;
  };

  function change<K extends keyof AlgoValues>(name: K, value: AlgoValues[K]) {
    setValues((current) => ({ ...current, [name]: value }));
    setPlaced(false);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAttempted(true);
    if (problems.size > 0) {
      return;
    }
    setFailure(null);
    place.mutate(algoBody(values), {
      onSuccess: () => {
        setPlaced(true);
        setAttempted(false);
        setValues((current) => ({ ...current, quantity: "", limitPrice: "" }));
      },
      onError: (error) => setFailure(error),
    });
  }

  const sideOptions = [
    { id: "BUY", text: String(t("side.BUY")) },
    { id: "SELL", text: String(t("side.SELL")) },
  ];
  const marketOptions = [
    { id: "spot", text: String(t("algo.market.spot")) },
    { id: "futures", text: String(t("algo.market.futures")) },
  ];
  const isTwap = kind === "TWAP";
  const sizeLabel = String(t(isTwap ? "algo.label.quantityTwap" : "algo.label.quantityVp"));

  return (
    <>
      <form
        className="card research-form bot-form"
        aria-labelledby={`bots-algo-${kind}-title`}
        onSubmit={submit}
        noValidate
      >
        <h2 id={`bots-algo-${kind}-title`} className="panel-title">
          {t(`bots.kind.${kind === "TWAP" ? "twap" : "vp"}`)}
        </h2>
        <p className="hint">{t(`bots.intro.${kind === "TWAP" ? "twap" : "vp"}`)}</p>

        <fieldset className="choice">
          <legend>{t("bots.group.market")}</legend>
          <TextInput
            id={`algo-${kind}-symbol`}
            label={t("bots.label.symbol")}
            help={t("bots.help.symbol")}
            error={errorText("symbol")}
            value={values.symbol}
            mode="text"
            onChange={(value) => change("symbol", value)}
          />
          <ChoiceInput
            id={`algo-${kind}-market`}
            label={t("algo.label.market")}
            value={values.market}
            options={marketOptions}
            onChange={(value) => change("market", value === "futures" ? "futures" : "spot")}
          />
          <ChoiceInput
            id={`algo-${kind}-side`}
            label={t("algo.label.side")}
            value={values.side}
            options={sideOptions}
            onChange={(value) => change("side", value === "SELL" ? "SELL" : "BUY")}
          />
        </fieldset>

        <fieldset className="choice">
          <legend>{t("bots.group.settings")}</legend>
          <TextInput
            id={`algo-${kind}-quantity`}
            label={sizeLabel}
            help={t("algo.help.quantity")}
            error={errorText("quantity")}
            value={values.quantity}
            onChange={(value) => change("quantity", value)}
          />
          <TextInput
            id={`algo-${kind}-duration`}
            label={t(isTwap ? "algo.label.duration" : "algo.label.timeLimit")}
            help={t("algo.help.duration")}
            error={errorText("duration")}
            value={values.duration}
            mode="numeric"
            onChange={(value) => change("duration", value)}
          />
          {limitAllowed(values) ? (
            <TextInput
              id={`algo-${kind}-limit`}
              label={t("algo.label.limitPrice")}
              help={t("algo.help.limitPrice")}
              error={errorText("limitPrice")}
              value={values.limitPrice}
              onChange={(value) => change("limitPrice", value)}
            />
          ) : null}
          {kind === "VP" ? (
            <ChoiceInput
              id={`algo-${kind}-urgency`}
              label={t("algo.label.urgency")}
              help={t("algo.help.urgency")}
              value={values.urgency}
              options={URGENCIES.map((id) => ({ id, text: String(t(`algo.urgency.${id}`)) }))}
              onChange={(value) => change("urgency", URGENCIES.find((id) => id === value) ?? "MEDIUM")}
            />
          ) : null}
        </fieldset>

        {failure !== null ? <ErrorNotice error={failure} /> : null}
        {placed ? (
          <p className="hint" role="status">
            {t("algo.placed")}
          </p>
        ) : null}
        <div className="form-actions">
          <button type="submit" className="submit buy" disabled={place.isPending}>
            {t("algo.action.place", { kind })}
          </button>
        </div>
      </form>
      <AlgoOrders />
    </>
  );
}
