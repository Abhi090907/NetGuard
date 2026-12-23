/**
 * Typed mirror of the NetGuard API (/api/v1).
 *
 * Every interface here is derived 1:1 from `backend/app/schemas/*.py` and
 * `backend/app/models/enums.py`. Keep the two in sync.
 */

// --- enum vocabularies (backend/app/models/enums.py) -----------------------

export type DeviceStatus = "online" | "unreachable" | "offline" | "unknown";

export type DeviceKind =
  | "router"
  | "computer"
  | "phone"
  | "smart_speaker"
  | "printer"
  | "media"
  | "iot"
  | "unknown";

export type EventType =
  | "DEVICE_DISCOVERED"
  | "DEVICE_SEEN_AGAIN"
  | "DEVICE_ONLINE"
  | "DEVICE_UNREACHABLE"
  | "DEVICE_RECOVERED"
  | "DEVICE_OFFLINE"
  | "DEVICE_DISAPPEARED"
  | "DEVICE_ADDRESS_CHANGED"
  | "HIGH_LATENCY"
  | "LATENCY_RECOVERED"
  | "PACKET_LOSS_DETECTED"
  | "PACKET_LOSS_RECOVERED"
  | "TCP_CHECK_FAILED"
  | "TCP_CHECK_RECOVERED"
  | "HTTP_CHECK_FAILED"
  | "HTTP_CHECK_RECOVERED"
  | "SCAN_STARTED"
  | "SCAN_COMPLETED"
  | "SCAN_FAILED"
  | "MONITORING_CYCLE_COMPLETED"
  | "MONITORING_CYCLE_FAILED"
  | "INCIDENT_OPENED"
  | "INCIDENT_RESOLVED"
  | "AUTOMATION_REQUESTED"
  | "AUTOMATION_EXECUTED";

export type Severity = "info" | "warning" | "critical";

export type MetricType =
  | "ping_latency_ms"
  | "ping_packet_loss_pct"
  | "tcp_connect_ms"
  | "http_response_ms"
  | "snmp_value";

export type ProbeType = "icmp" | "tcp" | "http" | "snmp";

export type ProbeStatus = "success" | "failure" | "timeout" | "error";

export type ObservationSource =
  | "arp"
  | "icmp"
  | "nmap"
  | "mdns"
  | "tcp"
  | "http"
  | "snmp"
  | "manual";

export type IncidentStatus = "open" | "investigating" | "resolved" | "reopened";

export type IncidentSeverity = "info" | "low" | "medium" | "high" | "critical";

export type IncidentGroup =
  | "reachability"
  | "performance"
  | "service"
  | "intermittent"
  | "network";

export type FindingCategory = "device" | "service" | "network";

export type StatementType = "observed_fact" | "hypothesis" | "unknown";

export type EvidenceStrength = "insufficient" | "low" | "medium" | "high";

export type EvidenceKind = "event" | "metric" | "device";

export type SimulationOutcome =
  | "ok"
  | "slow"
  | "lossy"
  | "unreachable"
  | "refused"
  | "http_error";

// --- pagination ------------------------------------------------------------

export interface Paged<T> {
  total: number;
  count: number;
  limit: number;
  offset: number;
  items: T[];
}

// --- health -----------------------------------------------------------------

export interface ComponentStatus {
  status: "up" | "down";
  detail: string | null;
}

export interface ReadinessResponse {
  status: "ready" | "degraded";
  service: string;
  version: string;
  environment: string;
  database: ComponentStatus;
  discovered_partitions?: number;
}

// --- devices ----------------------------------------------------------------

export interface DeviceRead {
  id: string;
  display_name: string;
  mac_address: string | null;
  ip_address: string | null;
  hostname: string | null;
  vendor: string | null;
  device_kind: DeviceKind;
  status: DeviceStatus;
  is_gateway: boolean;
  is_user_approved: boolean;
  first_seen: string;
  last_seen: string | null;
}

export type DeviceListResponse = Paged<DeviceRead>;

// --- discovery ----------------------------------------------------------------

export interface DiscoveryStatusResponse {
  mode: string;
  enabled: boolean;
  blocker: string | null;
  network_cidr: string | null;
  simulated: boolean;
  fixture: string | null;
  last_scan_at: string | null;
  last_scan_details: Record<string, unknown> | null;
}

export interface ObservedHost {
  ip_address: string;
  mac_address: string | null;
  hostname: string | null;
  vendor: string | null;
  is_gateway: boolean;
  source: ObservationSource;
  open_ports: number[];
}

export interface ScanResponse {
  mode: string;
  simulated: boolean;
  started_at: string;
  finished_at: string;
  duration_ms: number;
  hosts_found: number;
  source_summary: Record<string, number>;
  created: string[];
  updated: string[];
  disappeared: string[];
  hosts: ObservedHost[];
  warnings: string[];
}

// --- monitoring ---------------------------------------------------------------

export interface MetricRead {
  id: string;
  device_id: string;
  metric_type: MetricType;
  value: number;
  unit: string;
  source: ObservationSource | null;
  probe_status: ProbeStatus;
  details: Record<string, unknown>;
  recorded_at: string;
}

export interface MetricListResponse extends Paged<MetricRead> {
  device_id: string;
}

export interface LatencyStats {
  min: number;
  max: number;
  avg: number;
  median: number;
  p95: number;
  samples: number;
}

export interface PacketLossStats {
  avg: number;
  max: number;
  successful_probes: number;
  failed_probes: number;
}

export interface ProbeStats {
  probe_type: ProbeType;
  probes_total: number;
  counts: Record<string, number>;
  availability_pct: number | null;
  latency_ms: LatencyStats | null;
  packet_loss_pct: PacketLossStats | null;
  last_probe_at: string | null;
}

export interface ThresholdsRead {
  latency_warning_ms: number;
  packet_loss_warning_pct: number;
  failure_threshold: number;
  recovery_threshold: number;
}

export interface DeviceMonitoringSummary {
  device_id: string;
  display_name: string;
  window_seconds: number;
  since: string;
  probes: Record<string, ProbeStats>;
  open_conditions: string[];
  thresholds: ThresholdsRead;
}

export interface MonitoringTargetConfig {
  device_id: string;
  display_name: string | null;
  probe_type: ProbeType;
  enabled: boolean;
  implicit: boolean;
  port: number | null;
  url: string | null;
  interval_seconds: number;
  timeout_ms: number;
  target_id: string | null;
}

export interface MonitoringConfigResponse {
  mode: string;
  simulated: boolean;
  enabled: boolean;
  blocker: string | null;
  interval_seconds: number;
  timeout_ms: number;
  ping_count: number;
  implicit_icmp: boolean;
  thresholds: ThresholdsRead;
  targets: MonitoringTargetConfig[];
}

export interface TargetUpdate {
  device_id: string;
  probe_type: ProbeType;
  enabled?: boolean;
  port?: number | null;
  url?: string | null;
  interval_seconds?: number | null;
  timeout_ms?: number | null;
}

export interface EventRead {
  id: string;
  device_id: string | null;
  event_type: EventType;
  severity: Severity;
  source: ObservationSource | null;
  occurred_at: string;
  message: string;
  details: Record<string, unknown>;
}

export type EventListResponse = Paged<EventRead>;

export interface SchedulerState {
  enabled: boolean;
  running: boolean;
  interval_seconds: number | null;
  cycles_completed: number;
  cycles_skipped: number;
  cycles_failed: number;
  last_cycle_at: string | null;
  last_error: string | null;
}

export interface MonitoringStatusResponse {
  mode: string;
  enabled: boolean;
  blocker: string | null;
  simulated: boolean;
  interval_seconds: number;
  timeout_ms: number;
  ping_count: number;
  implicit_icmp: boolean;
  thresholds: ThresholdsRead;
  targets: Record<string, number>;
  open_conditions: number;
  open_conditions_by_type: Record<string, number>;
  scheduler: SchedulerState;
  last_cycle_at: string | null;
  last_cycle_details: Record<string, unknown> | null;
}

export interface CycleRequest {
  simulate?: Record<string, SimulationOutcome> | null;
}

export interface CycleResponse {
  execution: "synchronous";
  mode: string;
  simulated: boolean;
  started_at: string;
  finished_at: string;
  duration_ms: number;
  targets_total: number;
  targets_probed: number;
  targets_skipped: number;
  probes_succeeded: number;
  probes_failed: number;
  probes_errored: number;
  metrics_written: number;
  events: EventRead[];
  errors: string[];
}

// --- incidents ------------------------------------------------------------------

export interface EvidenceRead {
  id: string;
  kind: EvidenceKind;
  reference: string;
  event_id: string | null;
  metric_id: string | null;
  device_id: string | null;
  device_label: string | null;
  observed_at: string;
  summary: string;
  value: number | null;
  unit: string | null;
  details: Record<string, unknown>;
}

export interface EvidenceListResponse extends Paged<EvidenceRead> {
  finding_id: string;
}

export interface FindingSummary {
  id: string;
  report_id: string;
  incident_id: string | null;
  device_id: string | null;
  device_label: string | null;
  rule_id: string;
  category: FindingCategory;
  statement_type: StatementType;
  severity: IncidentSeverity;
  evidence_strength: EvidenceStrength;
  title: string;
  observed: string;
  interpretation: string | null;
  alternatives: string[];
  next_checks: string[];
  limitations: string[];
  observation_count: number;
  first_observed_at: string | null;
  last_observed_at: string | null;
  group_key: string | null;
}

export interface FindingRead extends FindingSummary {
  evidence: EvidenceRead[];
}

export type FindingListResponse = Paged<FindingSummary>;

export interface IncidentRead {
  id: string;
  group_key: string;
  group_class: IncidentGroup;
  title: string;
  description: string;
  severity: IncidentSeverity;
  status: IncidentStatus;
  device_id: string | null;
  device_label: string | null;
  device_ids: string[];
  opened_at: string;
  last_observed_at: string;
  resolved_at: string | null;
  resolution_notes: string | null;
  duration_seconds: number | null;
  investigation_count: number;
  finding_count: number;
}

export interface IncidentDetail extends IncidentRead {
  findings: FindingSummary[];
  findings_truncated: boolean;
  event_ids: string[];
}

export type IncidentListResponse = Paged<IncidentRead>;

export interface IncidentStatusUpdate {
  status: IncidentStatus;
  notes?: string | null;
}

export interface IncidentResolveRequest {
  notes?: string | null;
}

export interface IncidentReopenRequest {
  reason: string;
}

export interface IncidentSyncRead {
  created: string[];
  updated: string[];
  reopened: string[];
  resolved: string[];
}

// --- diagnostics ------------------------------------------------------------------

export interface ReportRead {
  id: string;
  incident_id: string | null;
  generated_at: string;
  window_seconds: number;
  window_start: string;
  window_end: string;
  summary: string;
  evidence_strength: EvidenceStrength;
  rules_version: string;
  parameters: Record<string, unknown>;
  limitations: string[];
  device_ids: string[];
  finding_count: number;
}

export interface ReportDetail extends ReportRead {
  findings: FindingSummary[];
}

export type ReportListResponse = Paged<ReportRead>;

export interface InvestigationRequest {
  device_ids?: string[] | null;
  window_seconds?: number | null;
  window_end?: string | null;
  incident_id?: string | null;
  create_incidents?: boolean | null;
  auto_resolve?: boolean | null;
}

export interface InvestigationResponse {
  execution: "synchronous";
  report: ReportDetail;
  findings: FindingSummary[];
  incidents: IncidentSyncRead;
}
