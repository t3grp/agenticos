"use client";

import { useId, useState } from "react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { ServiceCard } from "@/components/settings/service-card";
import { Button, ConfirmDialog, Input, Label, Switch } from "@/components/ui";
import { useBifrostKey, useOrganizations, usePermissions } from "@/hooks";
import { getErrorMessage } from "@/lib/api-error";
import type { Organization } from "@/types";
import { Perm } from "@/types/permissions";

/**
 * The managed Bifrost model in this organization (#509, #550): whether it is
 * available here, and whose key it runs on.
 *
 * On by default. The key is this organization's own when an Owner or Admin
 * has set one - sealed in the vault, shown back only as a hint - and the
 * deployment's fallback otherwise; the endpoint is always the deployment's
 * fixed one, so there is nothing here to repoint. Removing the
 * organization's key resumes the fallback; revoking the key at the gateway
 * is an external step. Gated on `org:settings`, matching the API, and hidden
 * rather than disabled.
 */
export function OrgBifrost({ org }: { org: Organization }) {
  const { can } = usePermissions();
  return can(Perm.orgSettings) ? <BifrostCard key={org.id} org={org} /> : null;
}

function BifrostCard({ org }: { org: Organization }) {
  const t = useTranslations("teams");
  const tErrors = useTranslations("errors");
  const { setBifrostEnabled } = useOrganizations();
  const { status, loadFailed, isSaving, setKey, removeKey } = useBifrostKey(org.id);
  const [switching, setSwitching] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [askingRemove, setAskingRemove] = useState(false);
  const inputId = useId();

  // Until the status read lands, the organization list's source is the best
  // answer available; the hint arrives with the read.
  const source = status?.key_source ?? org.bifrost_key_source ?? "none";
  const hint = status?.hint ?? null;

  const changeEnabled = async (enabled: boolean) => {
    setSwitching(true);
    try {
      await setBifrostEnabled(org.id, enabled);
      toast.success(enabled ? t("bifrostOn") : t("bifrostOff"));
    } catch (err) {
      toast.error(getErrorMessage(err, tErrors, t("bifrostFailed")));
    } finally {
      setSwitching(false);
    }
  };

  const saveKey = async () => {
    try {
      await setKey(apiKey.trim());
      setApiKey("");
      toast.success(t("bifrostKeySaved"));
    } catch (err) {
      toast.error(getErrorMessage(err, tErrors, t("bifrostKeySaveFailed")));
    }
  };

  const remove = async () => {
    try {
      await removeKey();
      setAskingRemove(false);
      toast.success(t("bifrostKeyRemoved"));
    } catch (err) {
      toast.error(getErrorMessage(err, tErrors, t("bifrostKeyRemoveFailed")));
    }
  };

  return (
    <div data-tour="org-bifrost">
      <ServiceCard
        action={
          <Switch
            checked={org.bifrost_model_enabled !== false}
            disabled={switching}
            onCheckedChange={(next) => void changeEnabled(next)}
            aria-label={t("bifrost")}
          />
        }
        title={t("bifrost")}
        description={t("bifrostDescription")}
      >
        <div className="space-y-3 px-(--card-pad) pb-(--card-pad)">
          <p className="text-muted-foreground text-sm">
            {source === "organization"
              ? hint
                ? t("bifrostKeyOrganizationHint", { hint })
                : t("bifrostKeyOrganization")
              : source === "deployment"
                ? t("bifrostKeyDeployment")
                : t("bifrostKeyNone")}
          </p>
          {loadFailed && <p className="text-destructive text-sm">{t("bifrostKeyLoadFailed")}</p>}
          <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-56 flex-1 space-y-1.5">
              <Label htmlFor={inputId}>{t("bifrostKeyLabel")}</Label>
              <Input
                id={inputId}
                type="password"
                autoComplete="off"
                value={apiKey}
                onChange={(event) => setApiKey(event.target.value)}
                placeholder={t("bifrostKeyPlaceholder")}
              />
            </div>
            <Button
              type="button"
              disabled={isSaving || apiKey.trim().length < 8}
              onClick={() => void saveKey()}
            >
              {source === "organization" ? t("bifrostKeyRotate") : t("bifrostKeySet")}
            </Button>
            {source === "organization" && (
              <Button
                type="button"
                variant="outline"
                disabled={isSaving}
                onClick={() => setAskingRemove(true)}
              >
                {t("bifrostKeyRemove")}
              </Button>
            )}
          </div>
        </div>
      </ServiceCard>
      <ConfirmDialog
        open={askingRemove}
        onOpenChange={setAskingRemove}
        title={t("bifrostKeyRemoveTitle")}
        description={t("bifrostKeyRemoveWhy")}
        confirmLabel={t("bifrostKeyRemove")}
        destructive
        loading={isSaving}
        onConfirm={() => void remove()}
      />
    </div>
  );
}
