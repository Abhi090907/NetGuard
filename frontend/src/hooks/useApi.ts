import { useCallback, useEffect, useRef, useState } from "react";

import { api, NetworkError } from "@/lib/api";

export type ConnectionState = "checking" | "online" | "offline";

export interface ApiState<T> {
  data: T | null;
  error: Error | null;
  /** True while the initial load has not finished. */
  loading: boolean;
  /** True while a refetch is running after initial load. */
  refreshing: boolean;
  refetch: () => void;
  lastUpdated: number | null;
}

/**
 * Minimal data-fetching hook with automatic periodic refresh and a guard
 * against stale responses landing after newer ones.
 */
export function useApi<T>(
  fetcher: () => Promise<T>,
  deps: readonly unknown[] = [],
  options: { refreshIntervalMs?: number } = {},
): ApiState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [lastUpdated, setLastUpdated] = useState<number | null>(null);
  const requestSeq = useRef(0);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  const load = useCallback((initial: boolean) => {
    const seq = ++requestSeq.current;
    if (initial) setLoading(true);
    else setRefreshing(true);
    fetcherRef
      .current()
      .then((result) => {
        if (seq !== requestSeq.current) return;
        setData(result);
        setError(null);
        setLastUpdated(Date.now());
      })
      .catch((err: unknown) => {
        if (seq !== requestSeq.current) return;
        setError(err instanceof Error ? err : new Error(String(err)));
      })
      .finally(() => {
        if (seq !== requestSeq.current) return;
        setLoading(false);
        setRefreshing(false);
      });
  }, []);

  useEffect(() => {
    load(true);
  }, [load, ...deps]); // eslint-disable-line react-hooks/exhaustive-deps

  const interval = options.refreshIntervalMs;
  useEffect(() => {
    if (!interval || interval < 1000) return;
    const id = window.setInterval(() => load(false), interval);
    return () => window.clearInterval(id);
  }, [load, interval]);

  const refetch = useCallback(() => load(false), [load]);

  return { data, error, loading, refreshing, refetch, lastUpdated };
}

/**
 * Global API connectivity state, polled from the readiness endpoint.
 * A single instance is created in the layout and shared via context.
 */
export function useConnection(pollMs = 15000): {
  state: ConnectionState;
  detail: string | null;
  refetch: () => void;
} {
  const [state, setState] = useState<ConnectionState>("checking");
  const [detail, setDetail] = useState<string | null>(null);
  const requestSeq = useRef(0);

  const check = useCallback(() => {
    const seq = ++requestSeq.current;
    api
      .readiness()
      .then((res) => {
        if (seq !== requestSeq.current) return;
        setState("online");
        setDetail(res.database.detail);
      })
      .catch((err: unknown) => {
        if (seq !== requestSeq.current) return;
        setState("offline");
        setDetail(err instanceof NetworkError ? "API unreachable" : "API degraded");
      });
  }, []);

  useEffect(() => {
    check();
    const id = window.setInterval(check, pollMs);
    return () => window.clearInterval(id);
  }, [check, pollMs]);

  return { state, detail, refetch: check };
}
