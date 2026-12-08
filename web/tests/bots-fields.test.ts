import { describe, expect, it } from "vitest";

import "../src/i18n";
import { i18n } from "../src/i18n";
import { ApiError } from "../src/api/client";
import { fieldMessage, knownFields, paramsOf, splitErrors, warningText, DEFAULTS, DEFAULT_COINS } from "../src/bots/fields";
import { durationText, gridRows } from "../src/bots/numbers";

const en = i18n.getFixedT("en");
const es = i18n.getFixedT("es");

describe("bot params", () => {
  it("leaves blank settings out and keeps decimals as the text the user typed", () => {
    const params = paramsOf("grid", { ...DEFAULTS.grid, trigger_price: "  ", stop_loss: "" }, []);
    expect(params).not.toHaveProperty("trigger_price");
    expect(params).not.toHaveProperty("stop_loss");
    expect(params.investment).toBe("1000");
    expect(params.sell_base_on_stop).toBe(false);
    expect(params.grids).toBe("10");
  });

  it("sends the rebalance coins as code and allocation", () => {
    const params = paramsOf("rebalance", DEFAULTS.rebalance, DEFAULT_COINS);
    expect(params.coins).toEqual([
      { coin: "BTC", allocation: "50" },
      { coin: "ETH", allocation: "50" },
    ]);
  });
});

describe("backend errors on fields", () => {
  const known = knownFields("grid");

  it("maps every named setting of a bot_params error to its field", () => {
    const error = new ApiError(400, {
      code: "bot_params",
      message: "2 setting(s) of the grid bot need changes: upper_price: must be above the lower price; grids: 1 is below 2",
      hint: "swap the two",
      details: {
        upper_price: "must be above the lower price. swap the two",
        grids: "1 is below 2. between 2 and 150",
        location: "upper_price",
      },
    });
    const split = splitErrors(error, known);
    expect(split.fields).toEqual({ upper_price: "must be above the lower price", grids: "1 is below 2" });
    expect(split.general).toBe(false);
  });

  it("maps a location-only error to the field it names", () => {
    const error = new ApiError(400, {
      code: "invalid_request",
      message: "The DCA preview needs a reference price.",
      hint: "pass reference_price",
      details: { location: "reference_price" },
    });
    expect(splitErrors(error, knownFields("dca")).fields).toEqual({
      reference_price: "The DCA preview needs a reference price.",
    });
  });

  it("sends an error that names no field of the form to the general notice", () => {
    const error = new ApiError(400, {
      code: "invalid_request",
      message: "Something else.",
      hint: null,
      details: { location: "quote" },
    });
    const split = splitErrors(error, known);
    expect(split.fields).toEqual({});
    expect(split.general).toBe(true);
  });

  it("translates the backend's English messages into Spanish and English", () => {
    expect(fieldMessage("1 is below 2", en)).toBe("1 is below the minimum 2.");
    expect(fieldMessage("1 is below 2", es)).toBe("1 está por debajo del mínimo 2.");
    expect(fieldMessage("allocations sum to 99, not 100", es)).toBe("Las asignaciones suman 99, no 100.");
    expect(fieldMessage("must be above the lower price", es)).toBe("Debe ser mayor que el precio inferior.");
    expect(fieldMessage("something new", es)).toBe("Revisa este ajuste.");
  });

  it("translates the outside-range warning", () => {
    const text = "the price is outside the range: nothing is placed until it returns";
    expect(warningText(text, es)).toBe("El precio está fuera del rango: no se coloca nada hasta que vuelva.");
  });
});

describe("bot numbers", () => {
  it("formats decimal strings for the locale and shows a dash for a missing value", () => {
    const rows = gridRows(
      {
        grid_profit: "12.5",
        floating_pnl: "-3.25",
        total_pnl: "9.25",
        apr: null,
        runtime_ms: 5_400_000,
        matched_trades: 4,
      },
      en,
      "en-US",
    );
    expect(rows.map((row) => row.value)).toEqual(["12.5", "-3.25", "9.25", "none", "1 h 30 min", "4"]);
  });

  it("writes a runtime in hours and minutes", () => {
    expect(durationText(3_660_000, es)).toBe("1 h 1 min");
  });
});
