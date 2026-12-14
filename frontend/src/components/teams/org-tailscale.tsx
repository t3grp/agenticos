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
 * Whether members here may enroll and use Tailscale network connections (#485).
 *
 * Off until an Owner or Admin turns it on, and only inside the deployment's
 * own ceiling: this is the organization's opt-in to its members reaching
 * devices on a tailnet from here, and it changes nothing for any other
 * organization. Turning it off refuses new enrollment and use at once;
 * existing connections stay readable and can still be paused or revoked, and
 * logout cleanup still settles. Gated on `org:settings`, matching the PATCH,
 * and hidden rather than disabled.
 */
export function OrgTailscale({ org }: { org: Organization }) {
  const { can } = usePermissions();
  return can(Perm.orgSettings) ? <TailscaleSwitch org={org} /> : null;
}

function TailscaleSwitch({ org }: { org: Organization }) {
  const t = useTranslations("teams");
  const tErrors = useTranslations("errors");
  const { setTailscaleEnabled } = useOrganizations();
  const [saving, setSaving] = useState(false);
  const [asking, setAsking] = useState(false);

  const change = async (enabled: boolean) => {
    setSaving(true);
    try {
      await setTailscaleEnabled(org.id, enabled);
      toast.success(enabled ? t("tailscaleOn") : t("tailscaleOff"));
      setAsking(false);
    } catch (err) {
      toast.error(getErrorMessage(err, tErrors, t("tailscaleFailed")));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div data-tour="org-tailscale">
      <ServiceCard
        action={
          <Switch
            checked={org.tailscale_enabled === true}
            disabled={saving}
            onCheckedChange={(next) => (next ? setAsking(true) : void change(false))}
            aria-label={t("tailscale")}
          />
        }
        title={t("tailscale")}
        description={t("tailscaleDescription")}
      />
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={t("tailscaleConfirmTitle")}
        description={t("tailscaleConfirmWhy")}
        confirmLabel={t("tailscaleConfirm")}
        loading={saving}
        onConfirm={() => void change(true)}
      />
    </div>
  );
}
