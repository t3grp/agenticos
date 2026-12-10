import { useTranslations } from "next-intl";

import {
  Button,
  Checkbox,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui";
import type { Agent } from "@/types/agents";

export type PersonalWhatsAppWarning =
  "terms_and_number_ban_risk" | "full_server_device_access" | "unofficial_protocol_breakage";

export type PersonalWhatsAppWarnings = Record<PersonalWhatsAppWarning, boolean>;

type ConsentWarningKey = "warningTerms" | "warningAccess" | "warningProtocol";
type ConsentAcceptanceKey = "acceptTerms" | "acceptAccess" | "acceptProtocol";

interface PersonalWhatsAppConsentProps {
  agents: Agent[];
  agentsLoading: boolean;
  agentsError: string | null;
  agentId: string;
  warnings: PersonalWhatsAppWarnings;
  canStart: boolean;
  isStarting: boolean;
  error: string | null;
  onAgentChange: (agentId: string) => void;
  onWarningChange: (warning: PersonalWhatsAppWarning, accepted: boolean) => void;
  onRetryAgents: () => void;
  onStart: () => void;
}

const WARNING_ROWS = [
  ["terms_and_number_ban_risk", "warningTerms", "acceptTerms"],
  ["full_server_device_access", "warningAccess", "acceptAccess"],
  ["unofficial_protocol_breakage", "warningProtocol", "acceptProtocol"],
] as const satisfies readonly (readonly [
  PersonalWhatsAppWarning,
  ConsentWarningKey,
  ConsentAcceptanceKey,
])[];

export function PersonalWhatsAppConsent({
  agents,
  agentsLoading,
  agentsError,
  agentId,
  warnings,
  canStart,
  isStarting,
  error,
  onAgentChange,
  onWarningChange,
  onRetryAgents,
  onStart,
}: PersonalWhatsAppConsentProps) {
  const t = useTranslations("pages.settings.personalWhatsApp");

  return (
    <div className="space-y-4 rounded-lg border p-4">
      <div className="space-y-1">
        <h4 className="text-sm font-medium">{t("consentTitle")}</h4>
        {WARNING_ROWS.map(([key, warning, acceptance]) => {
          const id = `personal-whatsapp-${key}`;
          return (
            <div key={key} className="bg-muted/40 flex items-start gap-3 rounded-md p-3">
              <Checkbox
                id={id}
                aria-describedby={`${id}-warning`}
                checked={warnings[key]}
                onCheckedChange={(checked) => onWarningChange(key, checked === true)}
                className="mt-0.5"
              />
              <div className="min-w-0 space-y-1">
                <p id={`${id}-warning`} className="text-sm leading-5">
                  {t(warning)}
                </p>
                <Label htmlFor={id} className="text-muted-foreground text-xs leading-5">
                  {t(acceptance)}
                </Label>
              </div>
            </div>
          );
        })}
      </div>
      <div className="space-y-2">
        <Label htmlFor="personal-whatsapp-agent">{t("agentLabel")}</Label>
        <Select
          value={agentId || undefined}
          onValueChange={onAgentChange}
          disabled={agentsLoading || agentsError !== null || agents.length === 0}
        >
          <SelectTrigger id="personal-whatsapp-agent" className="w-full sm:max-w-md">
            <SelectValue placeholder={t("agentPlaceholder")} />
          </SelectTrigger>
          <SelectContent>
            {agents.map((agent) => (
              <SelectItem key={agent.id} value={agent.id}>
                {agent.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {agentsLoading && <p className="text-muted-foreground text-xs">{t("loadingAgents")}</p>}
        {agentsError && (
          <div className="space-y-2">
            <p role="alert" className="text-destructive text-xs">
              {agentsError}
            </p>
            <Button variant="outline" size="sm" onClick={onRetryAgents}>
              {t("retry")}
            </Button>
          </div>
        )}
        {!agentsLoading && !agentsError && agents.length === 0 && (
          <p className="text-muted-foreground text-xs">{t("agentUnavailable")}</p>
        )}
      </div>
      {error && (
        <p role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
      <Button onClick={onStart} disabled={!canStart || isStarting}>
        {isStarting ? t("starting") : t("start")}
      </Button>
    </div>
  );
}
