"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import {
  getPersonalWhatsAppQr,
  PERSONAL_WHATSAPP_CONSENT_VERSION,
} from "@/lib/personal-whatsapp-api";
import { getErrorMessage } from "@/lib/api-error";
import { useAgents } from "@/hooks/use-agents";
import { usePersonalWhatsApp } from "@/hooks/use-personal-whatsapp";
import type { PersonalWhatsAppWarnings, PersonalWhatsAppWarning } from "@/components/settings/personal-whatsapp-consent";

const EMPTY_WARNINGS: PersonalWhatsAppWarnings = {
  terms_and_number_ban_risk: false,
  full_server_device_access: false,
  unofficial_protocol_breakage: false,
};

export function usePersonalWhatsAppCard() {
  const t = useTranslations("pages.settings.personalWhatsApp");
  const tErrors = useTranslations("errors");
  const personal = usePersonalWhatsApp();
  const {
    agents,
    isLoading: agentsLoading,
    error: agentsQueryError,
    refetch: refreshAgents,
  } = useAgents({
    enabled: personal.status?.available === true,
  });
  const agentsError = agentsQueryError
    ? getErrorMessage(agentsQueryError, tErrors, t("agentsLoadFailed"))
    : null;
  const agentsWithPublishAccess = agents.filter(
    (agent) => agent.status === "published" && agent.can_publish === true,
  );
  const [agentId, setAgentId] = useState("");
  const [warnings, setWarnings] = useState(EMPTY_WARNINGS);
  const [qr, setQr] = useState<{
    orgId: string | null;
    payload: string;
    expiresAt: string;
  } | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [qrExpired, setQrExpired] = useState(false);
  const [qrLoading, setQrLoading] = useState(false);
  const [qrError, setQrError] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const qrRequestId = useRef(0);
  const qrController = useRef<AbortController | null>(null);
  const activeOrgIdRef = useRef(personal.activeOrgId);
  const statusRef = useRef(personal.status);
  useLayoutEffect(() => {
    activeOrgIdRef.current = personal.activeOrgId;
    statusRef.current = personal.status;
  }, [personal.activeOrgId, personal.status]);

  const clearQr = useCallback(() => {
    qrRequestId.current += 1;
    qrController.current?.abort();
    qrController.current = null;
    setQr(null);
    setQrLoading(false);
    setQrError(false);
    setQrExpired(false);
  }, []);

  useEffect(() => {
    // Reset tenant-scoped selections and abort any QR request when the organization changes.
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Clearing sensitive state is required on organization change.
    setAgentId("");
    setWarnings(EMPTY_WARNINGS);
    setActionError(null);
    clearQr();
  }, [personal.activeOrgId, clearQr]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Abort and clear a QR when pairing is no longer valid.
    if (personal.status?.state !== "pairing" || personal.status.available !== true) clearQr();
  }, [personal.status?.available, personal.status?.state, clearQr]);

  useEffect(
    () => () => {
      qrRequestId.current += 1;
      qrController.current?.abort();
      qrController.current = null;
    },
    [],
  );

  useEffect(() => {
    if (!qr) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [qr]);

  const secondsRemaining = qr
    ? Math.max(0, Math.ceil((Date.parse(qr.expiresAt) - now) / 1000))
    : 0;

  useEffect(() => {
    if (!qr || secondsRemaining > 0) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- Erase the expired QR and its in-flight request immediately.
    clearQr();
    setQrExpired(true);
  }, [qr, secondsRemaining, clearQr]);

  const getQr = useCallback(async () => {
    if (personal.status?.state !== "pairing" || personal.status.available !== true) return;
    const requestOrgId = personal.activeOrgId;
    clearQr();
    setQrExpired(false);
    setQrLoading(true);
    const id = ++qrRequestId.current;
    const controller = new AbortController();
    qrController.current = controller;
    try {
      const result = await getPersonalWhatsAppQr(controller.signal);
      const currentStatus = statusRef.current;
      if (
        id !== qrRequestId.current ||
        activeOrgIdRef.current !== requestOrgId ||
        currentStatus?.available !== true ||
        currentStatus.state !== "pairing"
      ) {
        return;
      }
      const expiresAt = Date.parse(result.expires_at);
      if (!result.qr_code || !Number.isFinite(expiresAt) || expiresAt <= Date.now()) {
        setQrExpired(true);
        return;
      }
      setNow(Date.now());
      setQr({ orgId: requestOrgId, payload: result.qr_code, expiresAt: result.expires_at });
    } catch (cause) {
      if (id === qrRequestId.current && !(cause instanceof Error && cause.name === "AbortError")) {
        setQrError(true);
      }
    } finally {
      if (id === qrRequestId.current) {
        setQrLoading(false);
        qrController.current = null;
      }
    }
  }, [clearQr, personal.activeOrgId, personal.status]);

  const {
    start: startPersonal,
    unlink: unlinkPersonal,
    eraseAfterManualRemoval: erasePersonal,
  } = personal;

  const start = useCallback(async () => {
    setActionError(null);
    try {
      await startPersonal({
        agent_id: agentId,
        consent_version: PERSONAL_WHATSAPP_CONSENT_VERSION,
        accepted_warnings: {
          terms_and_number_ban_risk: true,
          full_server_device_access: true,
          unofficial_protocol_breakage: true,
        },
      });
      setAgentId("");
      setWarnings(EMPTY_WARNINGS);
    } catch {
      setActionError(t("startFailed"));
    }
  }, [agentId, setActionError, setAgentId, setWarnings, startPersonal, t]);

  const unlink = useCallback(async () => {
    clearQr();
    setActionError(null);
    try {
      await unlinkPersonal();
    } catch {
      setActionError(t("unlinkFailedAction"));
    }
  }, [clearQr, unlinkPersonal, t]);

  const eraseAfterManualRemoval = useCallback(async () => {
    clearQr();
    setActionError(null);
    try {
      await erasePersonal();
    } catch {
      setActionError(t("eraseFailedAction"));
    }
  }, [clearQr, erasePersonal, t]);

  const onWarningChange = useCallback((warning: PersonalWhatsAppWarning, accepted: boolean) => {
    setWarnings((current) => ({ ...current, [warning]: accepted }));
  }, []);
  const allWarningsAccepted = Object.values(warnings).every(Boolean);
  const canStart =
    personal.status?.available === true &&
    personal.status.state === "unlinked" &&
    !agentsLoading &&
    agentsError === null &&
    agentId !== "" &&
    agentsWithPublishAccess.some((agent) => agent.id === agentId) &&
    allWarningsAccepted;

  return {
    personal,
    agents: agentsWithPublishAccess,
    agentsLoading,
    agentsError,
    refreshAgents,
    agentId,
    setAgentId,
    warnings,
    onWarningChange,
    canStart,
    start,
    qrPayload:
      qr &&
      qr.orgId === personal.activeOrgId &&
      personal.status?.state === "pairing" &&
      personal.status.available === true &&
      secondsRemaining > 0
        ? qr.payload
        : null,
    secondsRemaining,
    qrExpired,
    qrLoading,
    qrError,
    getQr,
    actionError,
    unlink,
    isUnlinking: personal.isUnlinking,
    eraseAfterManualRemoval,
    isErasing: personal.isErasing,
  };
}
