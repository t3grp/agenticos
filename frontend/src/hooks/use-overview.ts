"use client";

import { useEffect, useEffectEvent } from "react";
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
  settleFollowUp,
  snoozeFollowUp,
  type FollowUp,
  type FollowUpStatus,
  type Overview,
  type SnoozeUntil,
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
  const t = useTranslations("overview.followUps");
  const key = qk.overview.page(scope);
  type Key = typeof key;
  const keep = (of: Key, page: Overview) => client.setQueryData(of, page);

  // Every write carries the page it was made for: an answer that lands after the
  // person switched organizations belongs to the one they left.
  const open = useMutation({
    mutationFn: (_of: Key) => openOverview(),
    onSuccess: (page, of) => keep(of, page),
  });
  const { mutate: say } = open;
  const reopen = useEffectEvent(() => say(key));
  useEffect(() => {
    if (ready) reopen();
  }, [ready, scope]);

  const query = useQuery({
    queryKey: key,
    queryFn: readOverview,
    enabled: ready && (open.isSuccess || open.isError),
    refetchInterval: REFRESH_MS,
  });
  const failed = (error: unknown) => toast.error(getErrorMessage(error, tErrors));
  const chooseAgent = useMutation({
    mutationFn: ({ agentId }: { of: Key; agentId: string }) => chooseOverviewAgent(agentId),
    // A read already on its way was asked before the choice, and would undo it.
    onMutate: ({ of }) => client.cancelQueries({ queryKey: of }),
    onSuccess: (page, { of }) => keep(of, page),
    onError: failed,
  });
  const move = useMutation({
    mutationFn: ({
      conversationId,
      groupId,
    }: {
      of: Key;
      conversationId: string;
      groupId: string | null;
    }) => moveOverviewChat(conversationId, groupId),
    onMutate: async ({ of, conversationId, groupId }) => {
      await client.cancelQueries({ queryKey: of });
      const before = client.getQueryData<Overview>(of);
      if (before)
        keep(of, {
          ...before,
          items: before.items.map((item) =>
            item.conversation_id === conversationId ? { ...item, group_id: groupId } : item,
          ),
        });
      return { before };
    },
    onError: (error, { of }, context) => {
      if (context?.before) keep(of, context.before);
      failed(error);
    },
    onSettled: (_moved, _error, { of }) => client.invalidateQueries({ queryKey: of }),
  });

  const settle = useMutation({
    mutationFn: ({ followUp, status }: { of: Key; followUp: FollowUp; status: FollowUpStatus }) =>
      settleFollowUp(followUp.id, status),
    onMutate: async ({ of, followUp }) => {
      await client.cancelQueries({ queryKey: of });
      const before = client.getQueryData<Overview>(of);
      if (before)
        keep(of, {
          ...before,
          follow_ups: before.follow_ups.filter((other) => other.id !== followUp.id),
        });
      return { before };
    },
    onSuccess: (_settled, { of, followUp, status }) => {
      if (status === "open") return;
      toast.success(t(status === "done" ? "markedDone" : "dismissed"), {
        action: {
          label: t("undo"),
          onClick: () => settle.mutate({ of, followUp, status: "open" }),
        },
      });
    },
    onError: (error, { of }, context) => {
      if (context?.before) keep(of, context.before);
      failed(error);
    },
    onSettled: (_settled, _error, { of }) => client.invalidateQueries({ queryKey: of }),
  });
  const snooze = useMutation({
    mutationFn: ({ followUp, until }: { of: Key; followUp: FollowUp; until: SnoozeUntil }) =>
      snoozeFollowUp(followUp.id, until),
    onSuccess: (_snoozed, { until }) => {
      toast.success(t(`snoozed.${until}`));
    },
    onError: failed,
    onSettled: (_snoozed, _error, { of }) => client.invalidateQueries({ queryKey: of }),
  });

  return {
    scope,
    overview: query.data ?? null,
    error: query.data ? null : query.error,
    retry: () => void query.refetch(),
    /** The page reads, but starting the ongoing chat failed: say so, not "no agent". */
    openFailed: open.isError,
    reopen: () => say(key),
    chooseAgent: (agentId: string) => chooseAgent.mutate({ of: key, agentId }),
    choosingAgent: chooseAgent.isPending,
    move: (conversationId: string, groupId: string | null) =>
      move.mutate({ of: key, conversationId, groupId }),
    followUpActions: {
      settle: (followUp: FollowUp, status: FollowUpStatus) =>
        settle.mutate({ of: key, followUp, status }),
      snooze: (followUp: FollowUp, until: SnoozeUntil) =>
        snooze.mutate({ of: key, followUp, until }),
    },
  };
}
