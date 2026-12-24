"use client";

import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { useTenantId } from "@/hooks/use-organizations";
import { getErrorMessage } from "@/lib/api-error";
import {
  chooseOverviewAgent,
  moveOverviewChat,
  openOverview,
  readOverview,
  type Overview,
} from "@/lib/overview-api";
import { qk } from "@/lib/query-keys";
import { useAuthStore } from "@/stores/auth-store";

// A run that parks is announced live and refreshes the page at once; this is for
// what a background look adds, and for a tab whose live connection dropped.
const REFRESH_MS = 15_000;

/**
 * The person's Overview page. Opening it is a write - it starts the ongoing chat and
 * asks for a look at what is new - so it is sent once per visit, and its answer is
 * the first thing shown.
 */
export function useOverview() {
  const tenant = useTenantId();
  const userId = useAuthStore((state) => state.user?.id);
  const scope = `${userId ?? "-"}:${tenant ?? "-"}`;
  const ready = !!tenant && !!userId;
  const client = useQueryClient();
  const tErrors = useTranslations("errors");
  const key = qk.overview.page(scope);
  const keep = (page: Overview) => client.setQueryData(key, page);

  const open = useMutation({ mutationFn: openOverview, onSuccess: keep });
  const { mutate: say } = open;
  useEffect(() => {
    if (ready) say();
  }, [ready, scope, say]);

  const query = useQuery({
    queryKey: key,
    queryFn: readOverview,
    enabled: ready && (open.isSuccess || open.isError),
    refetchInterval: REFRESH_MS,
  });
  const failed = (error: unknown) => toast.error(getErrorMessage(error, tErrors));
  const chooseAgent = useMutation({
    mutationFn: chooseOverviewAgent,
    onSuccess: keep,
    onError: failed,
  });
  const move = useMutation({
    mutationFn: ({ conversationId, groupId }: { conversationId: string; groupId: string | null }) =>
      moveOverviewChat(conversationId, groupId),
    onMutate: async ({ conversationId, groupId }) => {
      await client.cancelQueries({ queryKey: key });
      const before = client.getQueryData<Overview>(key);
      if (before)
        keep({
          ...before,
          items: before.items.map((item) =>
            item.conversation_id === conversationId ? { ...item, group_id: groupId } : item,
          ),
        });
      return { before };
    },
    onError: (error, _change, context) => {
      if (context?.before) keep(context.before);
      failed(error);
    },
    onSettled: () => client.invalidateQueries({ queryKey: key }),
  });

  return {
    scope,
    overview: query.data ?? null,
    error: query.data ? null : query.error,
    retry: () => void query.refetch(),
    chooseAgent: (agentId: string) => chooseAgent.mutate(agentId),
    choosingAgent: chooseAgent.isPending,
    move: (conversationId: string, groupId: string | null) =>
      move.mutate({ conversationId, groupId }),
  };
}
