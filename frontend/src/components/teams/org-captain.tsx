"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { ServiceCard } from "@/components/settings/service-card";
import { Switch } from "@/components/ui";
import { useOrganizations } from "@/hooks/use-organizations";
import { getErrorMessage } from "@/lib/api-error";
import type { Organization } from "@/types";

export function OrgCaptain({ org }: { org: Organization }) {
  const t = useTranslations("teams");
  const captain = useTranslations("captain");
  const errors = useTranslations("errors");
  const { setCaptainEnabled } = useOrganizations();
  const [saving, setSaving] = useState(false);

  const change = async (enabled: boolean) => {
    setSaving(true);
    try {
      await setCaptainEnabled(org.id, enabled);
      toast.success(t("captainSaved"));
    } catch (error) {
      toast.error(getErrorMessage(error, errors, t("captainSaveFailed")));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div data-tour="org-captain">
      <ServiceCard
        title={captain("title")}
        description={t("captainDescription")}
        action={
          <Switch
            checked={org.captain_enabled === true}
            disabled={saving}
            onCheckedChange={(enabled) => void change(enabled)}
            aria-label={captain("title")}
          />
        }
      />
    </div>
  );
}
