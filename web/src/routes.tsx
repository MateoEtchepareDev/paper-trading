import type { RouteObject } from "react-router";
import { Navigate } from "react-router";

import { Shell } from "./components/Shell";
import { ComparePage } from "./pages/ComparePage";
import { DataPage } from "./pages/DataPage";
import { AlertsPage } from "./pages/AlertsPage";
import { LivePage } from "./pages/LivePage";
import { MarketsPage } from "./pages/MarketsPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { OrdersPage } from "./pages/OrdersPage";
import { RunsPage } from "./pages/RunsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SpotPage } from "./pages/SpotPage";
import { StrategiesPage } from "./pages/StrategiesPage";
import { WalletPage } from "./pages/WalletPage";

export const routes: RouteObject[] = [
  {
    element: <Shell />,
    children: [
      { index: true, element: <Navigate to="/markets" replace /> },
      { path: "markets", element: <MarketsPage /> },
      { path: "spot", element: <SpotPage /> },
      { path: "spot/:symbol", element: <SpotPage /> },
      { path: "wallet", element: <WalletPage /> },
      { path: "orders", element: <OrdersPage /> },
      { path: "alerts", element: <AlertsPage /> },
      { path: "strategies", element: <StrategiesPage /> },
      { path: "runs", element: <RunsPage /> },
      { path: "compare", element: <ComparePage /> },
      { path: "live", element: <LivePage /> },
      { path: "data", element: <DataPage /> },
      { path: "settings", element: <SettingsPage /> },
      { path: "*", element: <NotFoundPage /> },
    ],
  },
];
