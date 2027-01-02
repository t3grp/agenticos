"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { qk } from "@/lib/query-keys";
import {
  bulkRoutineFleet,
  fetchRoutineFleet,
  type FleetBulkAction,
  type RoutineFleetQuery,
} from "@/lib/routine-fleet-api";

/**
 * The routine fleet admin view: the server-filtered, server-paged listing
 * behind the summary strip and table on the Routines page, plus the bulk
 * pause/resume over a selection. A bulk write invalidates every trigger
 * query under the shared prefix, so the fleet, the org list and the
 * per-agent panels all read the new state back.
 */
export function useRoutineFleet(query: RoutineFleetQuery) {
  const client = useQueryClient();
  const fleet = useQuery({
    queryKey: qk.triggers.fleet(
      query.search?.trim() ?? "",
      query.health ?? null,
      query.sort ?? "attention",
      query.skip ?? 0,
      query.limit ?? 50,
    ),
    queryFn: () => fetchRoutineFleet(query),
    placeholderData: (previous) => previous,
  });
  const bulk = useMutation({
    mutationFn: ({ action, triggerIds }: { action: FleetBulkAction; triggerIds: string[] }) =>
      bulkRoutineFleet(action, triggerIds),
    onSuccess: () => client.invalidateQueries({ queryKey: qk.triggers.all() }),
  });
  return { ...fleet, bulk };
}
