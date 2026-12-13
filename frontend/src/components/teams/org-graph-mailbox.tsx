"use client";

import { useState } from "react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { ServiceCard } from "@/components/settings/service-card";
import { ConfirmDialog, Switch } from "@/components/ui";
import { useOrganizations, usePermissions } from "@/hooks";
import { getErrorMessage } from "@/lib/api-error";
import type { Organization } from "@/types";
import { Perm } from "@/types/permissions";

/**
 * Whether workflow steps here may poll a Microsoft Graph mailbox (#469).
 *
 * Off until an Owner or Admin turns it on: the connected application account
 * holds `Mail.Read`, so this is the organization's opt-in to workflows reading
 * that mailbox, and it changes nothing for any other organization. Turning it
 * off refuses publish and execution at once and leaves the account connected.
 * Gated on `org:settings`, matching the PATCH, and hidden rather than disabled.
 */
export function OrgGraphMailbox({ org }: { org: Organization }) {
  const { can } = usePermissions();
  return can(Perm.orgSettings) ? <GraphMailboxSwitch org={org} /> : null;
}

function GraphMailboxSwitch({ org }: { org: Organization }) {
  const t = useTranslations("teams");
  const tErrors = useTranslations("errors");
  const { setGraphMailboxEnabled } = useOrganizations();
  const [saving, setSaving] = useState(false);
  const [asking, setAsking] = useState(false);

  const change = async (enabled: boolean) => {
    setSaving(true);
    try {
      await setGraphMailboxEnabled(org.id, enabled);
      toast.success(enabled ? t("graphMailboxOn") : t("graphMailboxOff"));
      setAsking(false);
    } catch (err) {
      toast.error(getErrorMessage(err, tErrors, t("graphMailboxFailed")));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div data-tour="org-graph-mailbox">
      <ServiceCard
        action={
          <Switch
            checked={org.graph_mailbox_enabled === true}
            disabled={saving}
            onCheckedChange={(next) => (next ? setAsking(true) : void change(false))}
            aria-label={t("graphMailbox")}
          />
        }
        title={t("graphMailbox")}
        description={t("graphMailboxDescription")}
      />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={t("graphMailboxConfirmTitle")}
        description={t("graphMailboxConfirmWhy")}
        confirmLabel={t("graphMailboxConfirm")}
        loading={saving}
        onConfirm={() => void change(true)}
      />
    </div>
  );
}
