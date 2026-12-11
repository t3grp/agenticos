"use client";

import { useCallback } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";

import { getErrorMessage } from "@/lib/api-error";
import { qk } from "@/lib/query-keys";
import {
  erasePersonalWhatsAppAfterManualRemoval,
  getPersonalWhatsAppStatus,
  startPersonalWhatsApp,
  unlinkPersonalWhatsApp,
  type PersonalWhatsAppStatus,
  type StartPersonalWhatsAppRequest,
} from "@/lib/personal-whatsapp-api";
import { useOrgStore } from "@/stores";

export function usePersonalWhatsApp() {
  const activeOrgId = useOrgStore((state) => state.activeOrgId);
  const queryClient = useQueryClient();
  const t = useTranslations("pages.settings.personalWhatsApp");
  const tErrors = useTranslations("errors");
  const queryKey = qk.whatsappPersonal.status(activeOrgId);
  const statusQuery = useQuery({
    queryKey,
    queryFn: getPersonalWhatsAppStatus,
    staleTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: (query) =>
      ["starting", "pairing", "unlink_pending"].includes(query.state.data?.state ?? "")
        ? 2500
        : false,
  });

  const updateStatus = useCallback(
    (update: Partial<PersonalWhatsAppStatus>) => {
      queryClient.setQueryData<PersonalWhatsAppStatus>(queryKey, (current) =>
        current ? { ...current, ...update } : current,
      );
    },
    [queryClient, queryKey],
  );
  const { refetch: refetchStatus } = statusQuery;
  const refresh = useCallback(async () => {
    await refetchStatus();
  }, [refetchStatus]);

  const startMutation = useMutation({
    mutationFn: (input: StartPersonalWhatsAppRequest) => startPersonalWhatsApp(input),
    onSuccess: async (result) => {
      updateStatus({ state: result.state, qr_expires_at: null });
      await queryClient.invalidateQueries({ queryKey });
    },
  });
  const unlinkMutation = useMutation({
    mutationFn: unlinkPersonalWhatsApp,
    onSuccess: async (result) => {
      updateStatus({
        state: result.state,
        unlink_status: result.unlink_status,
        manual_removal_required: result.manual_removal_required,
        qr_expires_at: null,
      });
      await queryClient.invalidateQueries({ queryKey });
    },
  });
  const eraseMutation = useMutation({
    mutationFn: erasePersonalWhatsAppAfterManualRemoval,
    onSuccess: async (result) => {
      updateStatus(result);
      await queryClient.invalidateQueries({ queryKey });
    },
  });

  const error = statusQuery.isError
    ? getErrorMessage(statusQuery.error, tErrors, t("statusFailed"))
    : null;

  return {
    activeOrgId,
    status: statusQuery.isError ? null : (statusQuery.data ?? null),
    isLoading: statusQuery.isLoading,
    error,
    refresh,
    start: startMutation.mutateAsync,
    isStarting: startMutation.isPending,
    unlink: unlinkMutation.mutateAsync,
    isUnlinking: unlinkMutation.isPending,
    eraseAfterManualRemoval: eraseMutation.mutateAsync,
    isErasing: eraseMutation.isPending,
  };
}
