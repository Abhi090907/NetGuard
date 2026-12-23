/**
 * Centralized NetGuard API client.
 *
 * Every call goes through `request()`, which normalises FastAPI error bodies
 * into `ApiError` with a human-readable message. There are no ad-hoc fetch
 * calls anywhere else in the app.
 */

import type {
  CycleRequest,
  CycleResponse,
  DeviceKind,
  DeviceListResponse,
  DeviceMonitoringSummary,
  DeviceRead,
  DeviceStatus,
  DiscoveryStatusResponse,
  EvidenceListResponse,
  EventListResponse,
  FindingListResponse,
  FindingRead,
  IncidentDetail,
  IncidentListResponse,
  IncidentReopenRequest,
  IncidentResolveRequest,
  IncidentStatusUpdate,
  InvestigationRequest,
  InvestigationResponse,
  MetricListResponse,
  MonitoringConfigResponse,
  MonitoringStatusResponse,
  Paged,
  ReadinessResponse,
  ReportDetail,
  ReportListResponse,
  ScanResponse,
  TargetUpdate,
} from "@/types/api";

const API_BASE = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly requestId: string | null;

  constructor(status: number, message: string, requestId: string | null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.requestId = requestId;
  }
}

export class NetworkError extends Error {
  constructor(message = "Cannot reach the NetGuard API") {
    super(message);
    this.name = "NetworkError";
  }
}

function buildQuery(params: Record<string, unknown>): string {
  const entries = Object.entries(params).filter(
    ([, value]) => value !== undefined && value !== null && value !== "",
  );
  if (entries.length === 0) return "";
  const search = new URLSearchParams();
  for (const [key, value] of entries) {
    if (Array.isArray(value)) {
      for (const item of value) search.append(key, String(item));
    } else {
      search.set(key, String(value));
    }
  }
  return `?${search.toString()}`;
}

async function request<T>(
  method: "GET" | "POST" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new NetworkError();
  }

  const requestId = response.headers.get("X-Request-ID");
  if (response.ok) {
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  let message = `Request failed with status ${response.status}`;
  try {
    const payload: unknown = await response.json();
    if (typeof payload === "object" && payload !== null && "detail" in payload) {
      const detail = (payload as { detail: unknown }).detail;
      if (typeof detail === "string") message = detail;
      else if (Array.isArray(detail)) {
        const parts = detail
          .map((entry) =>
            typeof entry === "object" && entry !== null && "msg" in entry
              ? String((entry as { msg: unknown }).msg)
              : null,
          )
          .filter(Boolean);
        if (parts.length > 0) message = parts.join("; ");
      }
    }
  } catch {
    // Non-JSON error body: keep the status message.
  }
  throw new ApiError(response.status, message, requestId);
}

export interface DeviceListParams {
  status?: DeviceStatus;
  kind?: DeviceKind;
  limit?: number;
  offset?: number;
}

export interface EventListParams {
  device_id?: string;
  event_type?: string;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export interface MetricListParams {
  metric_type?: string;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export interface IncidentListParams {
  status?: string;
  severity?: string;
  group_class?: string;
  device_id?: string;
  active_only?: boolean;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export interface ReportListParams {
  incident_id?: string;
  device_id?: string;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export interface FindingListParams {
  report_id?: string;
  incident_id?: string;
  device_id?: string;
  rule_id?: string;
  category?: string;
  statement_type?: string;
  min_strength?: string;
  limit?: number;
  offset?: number;
}

export const api = {
  // --- health ----------------------------------------------------------------
  readiness: () => request<ReadinessResponse>("GET", "/health/ready"),

  // --- devices ----------------------------------------------------------------
  devices: (params: DeviceListParams = {}) =>
    request<DeviceListResponse>("GET", `/devices${buildQuery({ limit: 200, ...params })}`),
  device: (id: string) => request<DeviceRead>("GET", `/devices/${id}`),

  // --- discovery ----------------------------------------------------------------
  discoveryStatus: () =>
    request<DiscoveryStatusResponse>("GET", "/discovery/status"),
  runScan: () => request<ScanResponse>("POST", "/discovery/scan"),

  // --- monitoring ----------------------------------------------------------------
  monitoringStatus: () =>
    request<MonitoringStatusResponse>("GET", "/monitoring/status"),
  monitoringConfig: () =>
    request<MonitoringConfigResponse>("GET", "/monitoring/config"),
  updateMonitoringTargets: (targets: TargetUpdate[]) =>
    request<MonitoringConfigResponse>("PATCH", "/monitoring/config", { targets }),
  runCycle: (payload?: CycleRequest) =>
    request<CycleResponse>("POST", "/monitoring/cycle", payload ?? {}),
  monitoringEvents: (params: EventListParams = {}) =>
    request<EventListResponse>(
      "GET",
      `/monitoring/events${buildQuery({ limit: 200, ...params })}`,
    ),
  deviceMetrics: (deviceId: string, params: MetricListParams = {}) =>
    request<MetricListResponse>(
      "GET",
      `/devices/${deviceId}/metrics${buildQuery({ limit: 500, ...params })}`,
    ),
  deviceMonitoring: (deviceId: string, windowSeconds = 3600) =>
    request<DeviceMonitoringSummary>(
      "GET",
      `/devices/${deviceId}/monitoring${buildQuery({ window_seconds: windowSeconds })}`,
    ),

  // --- incidents ----------------------------------------------------------------
  incidents: (params: IncidentListParams = {}) =>
    request<IncidentListResponse>(
      "GET",
      `/incidents${buildQuery({ limit: 100, ...params })}`,
    ),
  incident: (id: string) => request<IncidentDetail>("GET", `/incidents/${id}`),
  incidentFindings: (id: string, params: { limit?: number; offset?: number } = {}) =>
    request<Paged<import("@/types/api").FindingSummary>>(
      "GET",
      `/incidents/${id}/findings${buildQuery({ limit: 100, ...params })}`,
    ),
  updateIncidentStatus: (id: string, payload: IncidentStatusUpdate) =>
    request<IncidentDetail>("PATCH", `/incidents/${id}`, payload),
  resolveIncident: (id: string, payload: IncidentResolveRequest = {}) =>
    request<IncidentDetail>("POST", `/incidents/${id}/resolve`, payload),
  reopenIncident: (id: string, payload: IncidentReopenRequest) =>
    request<IncidentDetail>("POST", `/incidents/${id}/reopen`, payload),

  // --- diagnostics ----------------------------------------------------------------
  reports: (params: ReportListParams = {}) =>
    request<ReportListResponse>(
      "GET",
      `/diagnostics/reports${buildQuery({ limit: 50, ...params })}`,
    ),
  report: (id: string) => request<ReportDetail>("GET", `/diagnostics/reports/${id}`),
  reproduceReport: (id: string) =>
    request<InvestigationResponse>("POST", `/diagnostics/reports/${id}/reproduce`),
  findings: (params: FindingListParams = {}) =>
    request<FindingListResponse>(
      "GET",
      `/diagnostics/findings${buildQuery({ limit: 100, ...params })}`,
    ),
  finding: (id: string) => request<FindingRead>("GET", `/diagnostics/findings/${id}`),
  findingEvidence: (id: string, params: { limit?: number; offset?: number } = {}) =>
    request<EvidenceListResponse>(
      "GET",
      `/diagnostics/findings/${id}/evidence${buildQuery({ limit: 100, ...params })}`,
    ),
  investigate: (payload: InvestigationRequest) =>
    request<InvestigationResponse>("POST", "/diagnostics/investigate", payload),
};

export type Api = typeof api;
