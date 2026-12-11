import { useState } from "react";
import { useTranslations } from "next-intl";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  Button,
} from "@/components/ui";

interface PersonalWhatsAppRecoveryProps {
  manualRemovalRequired: boolean;
  busy: boolean;
  error: string | null;
  onRetry: () => void;
  onErase: () => void;
}

export function PersonalWhatsAppRecovery({
  manualRemovalRequired,
  busy,
  error,
  onRetry,
  onErase,
}: PersonalWhatsAppRecoveryProps) {
  const t = useTranslations("pages.settings.personalWhatsApp");
  const [open, setOpen] = useState(false);

  return (
    <div className="border-destructive/30 bg-destructive/[0.03] space-y-3 rounded-lg border p-4">
      <p className="text-destructive text-sm">{t("unlinkFailed")}</p>
      {manualRemovalRequired && (
        <div className="space-y-3">
          <p className="text-sm">{t("manualRemovalInstructions")}</p>
          <Button variant="outline" onClick={() => setOpen(true)} disabled={busy}>
            {t("manualRemovalButton")}
          </Button>
        </div>
      )}
      {error && (
        <p role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
      <Button variant="outline" onClick={onRetry} disabled={busy}>
        {t("retryUnlink")}
      </Button>
      <AlertDialog open={open} onOpenChange={setOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("eraseConfirmTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("eraseConfirmBody")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={onErase}>{t("eraseLocalData")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
