import { QueryClient } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter } from "react-router";

import { App } from "./App";
import "./i18n";
import { createLiveStore } from "./live/events";
import { maybeNotify } from "./live/notify";
import { routes } from "./routes";
import { initTheme } from "./theme/theme";
import "./theme/tokens.css";
import "./styles.css";

initTheme();

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 2, refetchOnWindowFocus: false } },
});

const live = createLiveStore({
  queryClient,
  notify: (event) => void maybeNotify(event, queryClient),
});
live.start();

const container = document.getElementById("root");
if (container === null) {
  throw new Error("The page has no #root element");
}

createRoot(container).render(
  <StrictMode>
    <App queryClient={queryClient} live={live} router={createBrowserRouter(routes)} />
  </StrictMode>,
);
