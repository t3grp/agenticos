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

interface PersonalWhatsAppUnlinkControlProps {
  buttonLabel: "unlinkButton" | "cancelPairing" | "cleanupFailedPairing";
  disabled: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => void;
}

export function PersonalWhatsAppUnlinkControl({
  buttonLabel,
  disabled,
  open,
  onOpenChange,
  onConfirm,
}: PersonalWhatsAppUnlinkControlProps) {
  const t = useTranslations("pages.settings.personalWhatsApp");

  return (
    <>
      <Button variant="outline" onClick={() => onOpenChange(true)} disabled={disabled}>
        {t(buttonLabel)}
      </Button>
      <AlertDialog open={open} onOpenChange={onOpenChange}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("unlinkConfirmTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("unlinkConfirmBody")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={onConfirm}>{t("unlinkConfirm")}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
