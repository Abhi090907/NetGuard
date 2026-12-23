import { createContext, useContext } from "react";

import type { ConnectionState } from "@/hooks/useApi";

export interface ConnectionContextValue {
  state: ConnectionState;
  detail: string | null;
  refetch: () => void;
}

export const ConnectionContext = createContext<ConnectionContextValue>({
  state: "checking",
  detail: null,
  refetch: () => undefined,
});

export function useConnectionContext(): ConnectionContextValue {
  return useContext(ConnectionContext);
}
