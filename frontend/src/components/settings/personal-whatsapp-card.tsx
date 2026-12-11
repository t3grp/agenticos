"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui";
import { PersonalWhatsAppConsent } from "@/components/settings/personal-whatsapp-consent";
import { PersonalWhatsAppPairing } from "@/components/settings/personal-whatsapp-pairing";
import { PersonalWhatsAppRecovery } from "@/components/settings/personal-whatsapp-recovery";
import { PersonalWhatsAppUnlinkControl } from "@/components/settings/personal-whatsapp-unlink-control";
import { usePersonalWhatsAppCard } from "@/hooks/use-personal-whatsapp-card";
import type { PersonalWhatsAppState } from "@/lib/personal-whatsapp-api";

type StateMessageKey =
  | "stateUnlinked"
  | "stateStarting"
  | "statePairing"
  | "stateLinked"
  | "stateFailed"
  | "unlinkPending"
  | "unlinkFailed";

const STATE_MESSAGES: Record<PersonalWhatsAppState, StateMessageKey> = {
  unlinked: "stateUnlinked",
  starting: "stateStarting",
  pairing: "statePairing",
  linked: "stateLinked",
  failed: "stateFailed",
  unlink_pending: "unlinkPending",
  unlink_failed: "unlinkFailed",
  manual_removal_required: "unlinkFailed",
};

const INACTIVE_GATE_STATES = new Set<PersonalWhatsAppState>(["unlinked", "starting", "pairing"]);

export function PersonalWhatsAppCard() {
  const t = useTranslations("pages.settings.personalWhatsApp");
  const [unlinkDialogOpen, setUnlinkDialogOpen] = useState(false);
  const card = usePersonalWhatsAppCard();
  const { personal } = card;
  const status = personal.status;
  const state = status?.state;
  const cleanupNeeded =
    state === "unlink_failed" ||
    state === "manual_removal_required" ||
    status?.manual_removal_required === true;
  const canCancelOrUnlink =
    state === "starting" || state === "pairing" || state === "linked" || state === "failed";

  return (
    <div className="space-y-4 rounded-lg border p-4">
      <div className="space-y-1">
        <h3 className="text-sm font-semibold">{t("title")}</h3>
        <p className="text-muted-foreground text-sm">{t("description")}</p>
      </div>
      {personal.isLoading ? (
        <p role="status" className="text-muted-foreground text-sm">
          {t("loadingStatus")}
        </p>
      ) : personal.error ? (
        <div className="space-y-2">
          <p role="alert" className="text-destructive text-sm">
            {personal.error}
          </p>
          <Button variant="outline" onClick={() => void personal.refresh()}>
            {t("retry")}
          </Button>
        </div>
      ) : status ? (
        <div className="space-y-4">
          <div className="space-y-1" aria-live="polite">
            <p role={cleanupNeeded ? "alert" : "status"} className="text-sm">
              {t(
                !status.available && INACTIVE_GATE_STATES.has(status.state)
                  ? "unavailable"
                  : !status.available && status.state === "linked"
                    ? "linkedUnavailable"
                    : STATE_MESSAGES[status.state],
              )}
            </p>
            {!status.available &&
              !INACTIVE_GATE_STATES.has(status.state) &&
              status.state !== "linked" && (
                <p className="text-muted-foreground text-sm">{t("unavailable")}</p>
              )}
            {status.unlink_status === "local_erased" && (
              <p className="text-muted-foreground text-sm">{t("localErasedNoProof")}</p>
            )}
          </div>
          {status.available && state === "unlinked" && (
            <PersonalWhatsAppConsent
              agents={card.agents}
              agentsLoading={card.agentsLoading}
              agentsError={card.agentsError}
              agentId={card.agentId}
              warnings={card.warnings}
              canStart={card.canStart}
              isStarting={personal.isStarting}
              error={card.actionError}
              onAgentChange={card.setAgentId}
              onWarningChange={card.onWarningChange}
              onRetryAgents={() => void card.refreshAgents()}
              onStart={() => void card.start()}
            />
          )}
          {state === "pairing" && status.available && (
            <PersonalWhatsAppPairing
              qrPayload={card.qrPayload}
              secondsRemaining={card.secondsRemaining}
              expired={card.qrExpired}
              loading={card.qrLoading}
              error={card.qrError}
              codeAvailable={status.qr_expires_at !== null}
              onGetQr={() => void card.getQr()}
            />
          )}
          {canCancelOrUnlink && (
            <PersonalWhatsAppUnlinkControl
              open={unlinkDialogOpen}
              onOpenChange={setUnlinkDialogOpen}
              buttonLabel={
                state === "linked"
                  ? "unlinkButton"
                  : state === "failed"
                    ? "cleanupFailedPairing"
                    : "cancelPairing"
              }
              disabled={personal.isUnlinking}
              onConfirm={() => void card.unlink()}
            />
          )}
          {state === "unlink_pending" && card.actionError && (
            <p role="alert" className="text-destructive text-sm">
              {card.actionError}
            </p>
          )}
          {state === "unlink_pending" && (
            <Button
              variant="outline"
              onClick={() => void card.unlink()}
              disabled={personal.isUnlinking}
            >
              {t("retryUnlink")}
            </Button>
          )}
          {card.actionError &&
            state !== "unlinked" &&
            state !== "failed" &&
            state !== "unlink_pending" &&
            !cleanupNeeded && (
              <p role="alert" className="text-destructive text-sm">
                {card.actionError}
              </p>
            )}
          {cleanupNeeded && (
            <PersonalWhatsAppRecovery
              manualRemovalRequired={
                status.manual_removal_required ||
                status.state === "manual_removal_required" ||
                status.unlink_status === "manual_removal_required"
              }
              busy={personal.isUnlinking || personal.isErasing}
              error={card.actionError}
              onRetry={() => void card.unlink()}
              onErase={() => void card.eraseAfterManualRemoval()}
            />
          )}
        </div>
      ) : null}
    </div>
  );
}
