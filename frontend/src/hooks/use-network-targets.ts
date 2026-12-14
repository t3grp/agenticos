"use client";

import { useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  createNetworkTarget,
  deleteNetworkTarget,
  listConnectionNetworkTargets,
  listSharedNetworkTargets,
  probeNetworkTarget,
} from "@/lib/network-connections-api";
import { qk } from "@/lib/query-keys";
import { useAuthStore, useOrgStore } from "@/stores";
import type { NetworkTargetCreateInput } from "@/types/network-connections";
import { isCurrentNetworkConnectionScope } from "./use-network-connections";

/**
 * Shared network targets (#485), scoped to the reader like the connections
 * hook: a result that lands after the user or organization changed is
 * refused rather than cached under the new scope.
 */
function useTargetScope() {
  const userId = useAuthStore((state) => state.user?.id);
  const orgId = useOrgStore((state) => state.activeOrgId);
  const scope = useMemo(() => (userId && orgId ? { userId, orgId } : null), [userId, orgId]);
  async function inScope<T>(run: () => Promise<T>): Promise<T> {
    if (!scope || !isCurrentNetworkConnectionScope(scope)) {
      throw new DOMException("scope_changed", "AbortError");
    }
    const result = await run();
    if (!isCurrentNetworkConnectionScope(scope)) {
      throw new DOMException("scope_changed", "AbortError");
    }
    return result;
  }
  return { userId, orgId, scope, inScope };
}

export function useSharedNetworkTargets(enabled: boolean) {
  const { userId, orgId, scope, inScope } = useTargetScope();
  const list = useQuery({
    queryKey: qk.networkTargets.shared(userId ?? "", orgId),
    queryFn: ({ signal }) => inScope(() => listSharedNetworkTargets(signal)),
    enabled: enabled && Boolean(scope),
    staleTime: 0,
    refetchOnWindowFocus: true,
    retry: false,
  });
  const probe = useMutation({
    mutationFn: (targetId: string) => inScope(() => probeNetworkTarget(targetId)),
  });
  return {
    targets: list.data?.items ?? [],
    total: list.data?.total ?? 0,
    error: list.error,
    isLoading: list.isLoading,
    isFetching: list.isFetching,
    refresh: () => list.refetch(),
    probe: probe.mutateAsync,
  };
}

export function useConnectionNetworkTargets(connectionId: string, enabled: boolean) {
  const { userId, orgId, scope, inScope } = useTargetScope();
  const client = useQueryClient();
  const list = useQuery({
    queryKey: qk.networkTargets.byConnection(userId ?? "", orgId, connectionId),
    queryFn: ({ signal }) => inScope(() => listConnectionNetworkTargets(connectionId, signal)),
    enabled: enabled && Boolean(scope),
    staleTime: 0,
    retry: false,
  });
  const invalidate = async () => {
    if (!scope || !isCurrentNetworkConnectionScope(scope)) return;
    await Promise.all([
      client.invalidateQueries({
        queryKey: qk.networkTargets.byConnection(scope.userId, scope.orgId, connectionId),
      }),
      client.invalidateQueries({
        queryKey: qk.networkTargets.shared(scope.userId, scope.orgId),
      }),
    ]);
  };
  const create = useMutation({
    mutationFn: (input: NetworkTargetCreateInput) =>
      inScope(() => createNetworkTarget(connectionId, input)),
    onSuccess: invalidate,
  });
  const remove = useMutation({
    mutationFn: (targetId: string) => inScope(() => deleteNetworkTarget(connectionId, targetId)),
    onSuccess: invalidate,
  });
  return {
    targets: list.data?.items ?? [],
    total: list.data?.total ?? 0,
    error: list.error,
    isLoading: list.isLoading,
    refresh: () => list.refetch(),
    create: create.mutateAsync,
    isCreating: create.isPending,
    remove: remove.mutateAsync,
    isRemoving: remove.isPending,
  };
}
