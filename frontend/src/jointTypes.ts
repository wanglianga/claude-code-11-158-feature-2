/* 联播协同域前端类型（与 backend/app/joint.py 的状态载荷对应） */

export type JointScope = "main" | "station" | "viewer";
export type Strategy = "collect" | "per_station";
export type SourceKind = "network" | "local" | "fill" | "emergency" | "own";
export type StationPhase =
  | "on_main"
  | "local_onair"
  | "ended_pending"
  | "waiting_fill"
  | "returned"
  | "emergency"
  | "exited";

export interface JointIdentity {
  scope: JointScope;
  station_id: string | null;
  role: string;
  label: string;
}

export interface JointSource {
  source_key: string;
  station_id: string;
  label: string;
  kind: SourceKind;
  approved: number | boolean;
  planned_sec: number;
  freq: number;
  note: string;
}

export interface JointInterval {
  id: number;
  station_id: string;
  source_key: string;
  start_sec: number;
  end_sec: number | null;
  command_id: string | null;
  context: string;
  note: string;
  duration_sec: number;
  open: boolean;
  source_label: string;
  source_kind: SourceKind | "unknown";
}

export interface JointSwitchRecord {
  id: number;
  command_id: string | null;
  station_id: string;
  from_source_key: string | null;
  to_source_key: string;
  context: string;
  result: "success" | "rejected" | "sent";
  requested_at_sec: number;
  actual_at_sec: number | null;
  actor_id: string | null;
  actor_name: string | null;
  sim_outcome: string | null;
  unchanged: number;
  detail_json: string | null;
}

export interface PlanItem {
  id: string;
  plan_id: string;
  seq: number;
  source_key: string;
  title: string;
  duration_sec: number;
  material_ready: number;
  material_ready_at_sec: number | null;
}

export interface JointPlan {
  id: string;
  station_id: string;
  window_id: string;
  status: "active" | "cancelled" | "done";
  created_by: string | null;
  updated_at_sec: number;
  note: string;
  items: PlanItem[];
  total_duration_sec: number;
  window_start_sec: number;
  window_end_sec: number;
  projected_end_sec: number;
  next_safe_sec: number | null;
  margin_to_next_safe_sec: number | null;
  margin_to_common_sec: number | null;
  plan_legal: boolean;
  safe_points: number[];
}

export interface JointAnomaly {
  id: number;
  kind: "missing_common" | "return_failed" | string;
  severity: string;
  station_id: string | null;
  at_sec: number;
  title: string;
  expected: Record<string, unknown>;
  actual: Record<string, unknown>;
  missing_sec: number;
  status: "open" | "resolved";
  created_at_sec: number;
  resolved_at_sec: number | null;
  note: string;
  station_name: string | null;
  station_code: string | null;
}

export interface JointTodo {
  id: number;
  station_id: string | null;
  text: string;
  kind: string;
  owner: string;
  status: "open" | "done";
  created_at_sec: number;
  done_at_sec: number | null;
  global_todo_id: number | null;
  station_name: string | null;
}

export interface JointEvent {
  id: number;
  at_sec: number;
  actor_name: string;
  type: string;
  station_id: string | null;
  message: string;
  detail?: unknown;
}

export interface MainItem {
  id: string;
  seq: number;
  title: string;
  kind_label: string;
  start_sec: number;
  end_sec: number;
  kind: string;
  must_join: number;
  note: string;
  crossed?: boolean;
  overlap_start_sec?: number | null;
  overlap_end_sec?: number | null;
  overlap_sec?: number;
  replaceable_in_window?: boolean;
}

export interface JointWindow {
  id: string;
  title: string;
  start_sec: number;
  end_sec: number;
  safe_points_json: string;
  common_item_id: string | null;
  common_start_sec: number | null;
  replaceable_json: string;
  status: "published" | "withdrawn";
  created_by: string | null;
  created_at_sec: number;
  withdrawn_at_sec: number | null;
  withdraw_reason: string | null;
  safe_points: number[];
  replaceable: string[];
  crossed_items: MainItem[];
  all_main_items: MainItem[];
  phase: "scheduled" | "active" | "finished" | "withdrawn";
}

export interface JointStation {
  id: string;
  code: string;
  name: string;
  kind: "main" | "local";
  user_id: string | null;
  status: "active" | "exited";
  exit_at_sec: number | null;
  exit_reason: string | null;
  sim_fault: "ok" | "reject_once" | "reject_all";
  current_source_key: string | null;
  fill_source_key: string | null;
  emergency_source_key: string | null;
  own_source_key: string | null;
  end_confirm_sec: number | null;
  end_confirm_by: string | null;
  returned_at_sec: number | null;
  sources: JointSource[];
  current_source: JointSource | null;
  current_interval: JointInterval | null;
  intervals: JointInterval[];
  records: JointSwitchRecord[];
  plan: JointPlan | null;
  usage_sec: Record<string, number>;
  actual_fill_sec: number;
  actual_local_sec: number;
  actual_emergency_sec: number;
  actual_network_sec: number;
  target_safe_sec: number | null;
  phase: StationPhase;
  anomalies: JointAnomaly[];
  participating: boolean;
}

export interface StrategyRow {
  station_id: string;
  confirm_sec: number;
  return_sec: number | null;
  fill_sec: number;
  fill_interval: [number, number] | null;
  transition_listen_sec: number | null;
  legal: boolean;
  transition_extra_sec?: number | null;
}

export interface StrategyOutcome {
  safe_points: number[];
  optional_window: [number, number];
  common_start_sec: number;
  collect: { strategy: Strategy; release_sec: number | null; stations: StrategyRow[] };
  per_station: { strategy: Strategy; stations: StrategyRow[] };
  input?: Record<string, number>;
  highlights?: Record<string, string | number>;
}

export interface PrepCheck {
  code: string;
  label: string;
  ok: boolean;
  detail: string;
}

export interface JointState {
  session: { id: string; title: string; now_sec: number; strategy: Strategy; version: number };
  identity: JointIdentity;
  clock: { now_sec: number; strategy: Strategy; version: number };
  windows: JointWindow[];
  main_items: MainItem[];
  stations: JointStation[];
  sources: JointSource[];
  records: JointSwitchRecord[];
  events: JointEvent[];
  todos: JointTodo[];
  anomalies: JointAnomaly[];
  canonical_case: StrategyOutcome;
  live_comparison: StrategyOutcome | null;
  next_common: (MainItem & { phase: string }) | null;
  prep_checks: PrepCheck[];
  summary: {
    local_count: number;
    participant_count: number;
    confirmed_count: number;
    returned_count: number;
    all_returned: boolean;
    open_anomaly_count: number;
    open_todo_count: number;
    now_sec: number;
    common_start_sec: number;
  };
}
