import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import type { ComponentProps } from "react";
import { RouterProvider } from "react-router";

import type { LiveStore } from "./live/events";
import { LiveContext } from "./live/context";

export interface AppProps {
  queryClient: QueryClient;
  live: LiveStore;
  router: ComponentProps<typeof RouterProvider>["router"];
}

export function App({ queryClient, live, router }: AppProps) {
  return (
    <QueryClientProvider client={queryClient}>
      <LiveContext.Provider value={live}>
        <RouterProvider router={router} />
      </LiveContext.Provider>
    </QueryClientProvider>
  );
}
