import { apiClient } from "@/lib/api-client";
import type { EventSource, ScheduleKind, TriggerType } from "@/types/triggers";

/**
 * The routine fleet admin view (bot-team slice 2, UI): every routine in the
 * organization with the health, failure and cost facts an operator triages
 * by, and the bulk pause/resume that acts on a selection. Mirrors
 * `backend/app/schemas/routine_fleet.py`; the endpoints are
 * `GET /triggers/fleet` and `POST /triggers/fleet/bulk`.
 */

/** One headline state per routine, most-blocking first (server precedence). */
export type FleetHealth =
  | "active"
  | "paused"
  | "auto_stopped"
  | "setup_required"
  | "budget_paused"
  | "overdue"
  | "failing"
  | "never_run"
  | "stale";

export type FleetSort = "attention" | "next_fire" | "last_fired" | "cost" | "name";

export type FleetBulkAction = "pause" | "resume";

export interface RoutineFleetItem {
  trigger_id: string;
  agent_id: string;
  agent_name: string;
  agent_slug: string;
  name: string | null;
  trigger_type: TriggerType;
  schedule_kind: ScheduleKind;
  interval_seconds: number | null;
  cron_expression: string | null;
  time_zone: string | null;
  event_source: EventSource | null;
  is_active: boolean;
  can_manage: boolean;
  health: FleetHealth;
  never_run: boolean;
  stale: boolean;
  overdue: boolean;
  failing: boolean;
  setup_required: boolean;
  paused_for_budget: boolean;
  created_by_user_id: string | null;
  last_fired_at: string | null;
  next_fire_at: string | null;
  ends_at: string | null;
  last_run_status: string | null;
  last_run_at: string | null;
  consecutive_failures: number;
  max_failures: number | null;
  auto_stopped_at: string | null;
  monthly_budget_usd: number | string | null;
  spent_this_month: number | string;
  cost_window_usd: number | string;
  runs_window: number;
  failed_runs_window: number;
  blocked_attempts_window: number;
  created_at: string;
  updated_at: string | null;
}

export interface RoutineFleetSummary {
  total: number;
  active: number;
  paused: number;
  auto_stopped: number;
  setup_required: number;
  budget_paused: number;
  overdue: number;
  failing: number;
  never_run: number;
  stale: number;
  cost_window_usd: number | string;
  runs_window: number;
  failed_runs_window: number;
  blocked_attempts_window: number;
}

export interface RoutineFleetList {
  items: RoutineFleetItem[];
  total: number;
  summary: RoutineFleetSummary;
  window_days: number;
  stale_after_days: number;
  generated_at: string;
}

export interface RoutineFleetBulkItem {
  trigger_id: string;
  outcome: "changed" | "unchanged" | "refused";
  reason: string | null;
  is_active: boolean | null;
}

export interface RoutineFleetBulkResult {
  action: FleetBulkAction;
  items: RoutineFleetBulkItem[];
  changed: number;
  unchanged: number;
  refused: number;
}

export interface RoutineFleetQuery {
  search?: string;
  health?: FleetHealth | null;
  sort?: FleetSort;
  skip?: number;
  limit?: number;
}

/** The server's ceiling for one bulk call; a larger selection is refused. */
export const FLEET_BULK_MAX = 100;

/** Rows per page of the fleet table. */
export const FLEET_PAGE_SIZE = 50;

/**
 * How many routines need an operator, from the summary's headline counts:
 * failing, auto-stopped, setup required, budget-paused and overdue. Paused,
 * never-run and stale are states, not incidents, and have their own tiles.
 */
export function fleetAttentionCount(summary: RoutineFleetSummary): number {
  return (
    summary.failing +
    summary.auto_stopped +
    summary.setup_required +
    summary.budget_paused +
    summary.overdue
  );
}

/** The chip register for a headline state. */
export function fleetHealthVariant(
  health: FleetHealth,
): "destructive" | "warning" | "success" | "outline" {
  switch (health) {
    case "failing":
    case "auto_stopped":
      return "destructive";
    case "setup_required":
    case "budget_paused":
    case "overdue":
    case "never_run":
    case "stale":
      return "warning";
    case "active":
      return "success";
    case "paused":
      return "outline";
  }
}

/** The fleet listing, filtered and paged by the server. */
export function fetchRoutineFleet(query: RoutineFleetQuery): Promise<RoutineFleetList> {
  const params = new URLSearchParams();
  const search = query.search?.trim();
  if (search) params.set("search", search);
  if (query.health) params.set("health", query.health);
  params.set("sort", query.sort ?? "attention");
  params.set("skip", String(query.skip ?? 0));
  params.set("limit", String(query.limit ?? FLEET_PAGE_SIZE));
  return apiClient.get<RoutineFleetList>(`/triggers/fleet?${params.toString()}`);
}

/** Pause or resume the named routines; each is judged on its own server-side. */
export function bulkRoutineFleet(
  action: FleetBulkAction,
  triggerIds: string[],
): Promise<RoutineFleetBulkResult> {
  return apiClient.post<RoutineFleetBulkResult>("/triggers/fleet/bulk", {
    action,
    trigger_ids: triggerIds,
  });
}
