import { QrCode } from "@/components/mobile/qr-code";
import { Button } from "@/components/ui";
import { useTranslations } from "next-intl";

interface PersonalWhatsAppPairingProps {
  qrPayload: string | null;
  secondsRemaining: number;
  expired: boolean;
  loading: boolean;
  error: boolean;
  codeAvailable: boolean;
  onGetQr: () => void;
}

export function PersonalWhatsAppPairing({
  qrPayload,
  secondsRemaining,
  expired,
  loading,
  error,
  codeAvailable,
  onGetQr,
}: PersonalWhatsAppPairingProps) {
  const t = useTranslations("pages.settings.personalWhatsApp");
  const live = qrPayload !== null && secondsRemaining > 0;

  return (
    <div className="space-y-4 rounded-lg border p-4">
      <div className="space-y-1">
        <h4 className="text-sm font-medium">{t("pairingTitle")}</h4>
        <p className="text-muted-foreground text-sm">{t("pairingSteps")}</p>
      </div>
      <div className="flex flex-col items-center gap-4 sm:flex-row sm:items-start">
        {live ? (
          <div className="flex size-[224px] shrink-0 items-center justify-center rounded-xl bg-white">
            <QrCode value={qrPayload} label={t("qrLabel")} size={208} />
          </div>
        ) : null}
        <div className="space-y-3">
          {live ? (
            <p role="status" aria-live="polite" className="text-sm">
              {t("qrExpiresIn", { seconds: secondsRemaining })}
            </p>
          ) : expired ? (
            <p role="status" className="text-sm">
              {t("qrExpired")}
            </p>
          ) : !codeAvailable ? (
            <p role="status" className="text-sm">
              {t("qrWaiting")}
            </p>
          ) : null}
          {error && (
            <p role="alert" className="text-destructive text-sm">
              {t("qrFailed")}
            </p>
          )}
          {!live && (
            <Button onClick={onGetQr} disabled={loading || !codeAvailable}>
              {loading ? t("loadingQr") : expired ? t("refreshQr") : t("showQr")}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
