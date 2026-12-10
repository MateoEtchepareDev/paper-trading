import type { components } from "./schema";

type Schemas = components["schemas"];

export type Ticker = Schemas["TickerOut"];
export type PublicTrade = Schemas["PublicTradeOut"];
export type Candle = Schemas["CandleOut"];
export type Market = Schemas["MarketOut"];
export type Order = Schemas["papertrading__adapters__inbound__rest__schemas__OrderOut"];
export type Fill = Schemas["papertrading__adapters__inbound__rest__schemas__FillOut"];
export type Position = Schemas["PositionOut"];
export type FuturesPosition = Schemas["FuturesPositionOut"];
export type Balance = Schemas["BalanceOut"];
export type SubWallet = Schemas["SubWalletOut"];
export type LedgerRow = Schemas["LedgerOut"];
export type Settings = Schemas["SettingsOut"];
export type Fees = Schemas["FeesOut"];
export type CancelResult = Schemas["CancelOut"];
export type FeedEvent = Schemas["papertrading__adapters__inbound__rest__routes__events__EventOut"];
export type Alert = Schemas["AlertOut"];
export type AlertsState = Schemas["AlertsOut"];
export type PlaceOrderBody = Schemas["PlaceOrderIn"];
