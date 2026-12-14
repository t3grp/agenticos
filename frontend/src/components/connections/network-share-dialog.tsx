"use client";

import { useTranslations } from "next-intl";

import { SharingPanel } from "@/components/sharing/sharing-panel";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui";
import { DIALOG_FORM, DIALOG_SCROLL } from "@/lib/dialog-sizes";
import { cn } from "@/lib/utils";

/**
 * Share one network connection or target (#485) through the generic panel:
 * members and groups at `use` or `edit`, existing grants, revoke, and the
 * general-access visibility the backend accepts for these rows.
 */
export function NetworkShareDialog({
  resourceType,
  resourceId,
  name,
  canManage,
  onOpenChange,
}: {
  resourceType: "network_connection" | "network_target";
  resourceId: string;
  name: string;
  canManage: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const t = useTranslations("networkConnections");
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent className={cn(DIALOG_FORM, DIALOG_SCROLL)}>
        <DialogHeader>
          <DialogTitle>
            {resourceType === "network_target"
              ? t("shareDialog.targetTitle", { label: name })
              : t("shareDialog.connectionTitle", { name })}
          </DialogTitle>
          <DialogDescription>{t("shareDialog.description")}</DialogDescription>
        </DialogHeader>
        <SharingPanel resourceType={resourceType} resourceId={resourceId} canManage={canManage} />
      </DialogContent>
    </Dialog>
  );
}
