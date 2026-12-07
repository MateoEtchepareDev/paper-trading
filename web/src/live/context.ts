import { createContext, useContext } from "react";

import type { LiveStore } from "./events";

export const LiveContext = createContext<LiveStore | null>(null);

export function useLiveStore(): LiveStore {
  const store = useContext(LiveContext);
  if (store === null) {
    throw new Error("useLiveStore needs a LiveContext provider");
  }
  return store;
}
