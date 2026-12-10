import type { RouteObject } from "react-router";
import { Navigate } from "react-router";

import { Shell } from "./components/Shell";
import { ComparePage } from "./pages/ComparePage";
import { DataPage } from "./pages/DataPage";
import { FuturesPage } from "./pages/FuturesPage";
import { AgentComparePage } from "./pages/AgentComparePage";
import { AgentDetailPage } from "./pages/AgentDetailPage";
import { AgentsPage } from "./pages/AgentsPage";
import { BotsPage } from "./pages/BotsPage";
import { AlertsPage } from "./pages/AlertsPage";
import { LiveDetailPage } from "./pages/LiveDetailPage";
import { LivePage } from "./pages/LivePage";
import { MarginPage } from "./pages/MarginPage";
import { MarketsPage } from "./pages/MarketsPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { OrdersPage } from "./pages/OrdersPage";
import { ReplayPage } from "./pages/ReplayPage";
import { RunDetailPage } from "./pages/RunDetailPage";
import { RunsPage } from "./pages/RunsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SpotPage } from "./pages/SpotPage";
import { SweepNewPage, SweepPage } from "./pages/SweepPage";
import { SweepsPage } from "./pages/SweepsPage";
import { StrategiesPage } from "./pages/StrategiesPage";
import { StrategyVersionPage } from "./pages/StrategyVersionPage";
import { WalletPage } from "./pages/WalletPage";

export const routes: RouteObject[] = [
  {
    element: <Shell />,
    children: [
      { index: true, element: <Navigate to="/markets" replace /> },
      { path: "markets", element: <MarketsPage /> },
      { path: "spot", element: <SpotPage /> },
      { path: "spot/:symbol", element: <SpotPage /> },
      { path: "futures", element: <FuturesPage /> },
      { path: "futures/:symbol", element: <FuturesPage /> },
      { path: "margin", element: <MarginPage /> },
      { path: "wallet", element: <WalletPage /> },
      { path: "orders", element: <OrdersPage /> },
      { path: "alerts", element: <AlertsPage /> },
      { path: "strategies", element: <StrategiesPage /> },
      { path: "strategies/:name/:version", element: <StrategyVersionPage /> },
      { path: "replay", element: <ReplayPage /> },
      { path: "runs", element: <RunsPage /> },
      { path: "runs/:id", element: <RunDetailPage /> },
      { path: "sweeps", element: <SweepsPage /> },
      { path: "sweeps/new", element: <SweepNewPage /> },
      { path: "sweeps/:id", element: <SweepPage /> },
      { path: "compare", element: <ComparePage /> },
      { path: "live", element: <LivePage /> },
      { path: "live/:id", element: <LiveDetailPage /> },
      { path: "agents", element: <AgentsPage /> },
      { path: "agents/compare", element: <AgentComparePage /> },
      { path: "agents/:id", element: <AgentDetailPage /> },
      { path: "bots", element: <BotsPage /> },
      { path: "data", element: <DataPage /> },
      { path: "settings", element: <SettingsPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
