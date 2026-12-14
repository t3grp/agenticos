"use client";

import { useId, useState } from "react";
import type { ConnectedAccount } from "@/types/mirage";
import { useTranslations } from "next-intl";
import { Button, Checkbox, Input, Label } from "@/components/ui";
import { useConnectedAccounts } from "@/hooks/use-connected-accounts";
import { ConnectedAccountDialog } from "./connected-account-dialog";

const REFERENCE_OPERATIONS = [
  "list_vendors",
  "list_accounts",
  "list_dimensions",
  "list_dimension_values",
  "list_tax_groups",
  "list_currencies",
] as const;

interface SettingsState {
  request_timeout_seconds: number;
  read_retries: number;
  max_response_bytes: number;
  max_attachment_bytes: number;
  max_lines: number;
  max_dimensions: number;
  reference_top: number;
  max_reference_rows: number;
  reference_fields: Record<string, string>;
}

const DEFAULTS: SettingsState = {
  request_timeout_seconds: 30,
  read_retries: 0,
  max_response_bytes: 8_000_000,
  max_attachment_bytes: 7_500_000,
  max_lines: 500,
  max_dimensions: 1000,
  reference_top: 100,
  max_reference_rows: 500,
  reference_fields: {},
};

function initialSettings(account?: ConnectedAccount): SettingsState {
  const saved = account?.business_central?.settings;
  if (!saved) return DEFAULTS;
  return {
    ...saved,
    reference_fields: Object.fromEntries(
      Object.entries(saved.reference_fields).map(([op, fields]) => [op, fields.join(", ")]),
    ),
  };
}

function payloadSettings(state: SettingsState) {
  return {
    ...state,
    reference_fields: Object.fromEntries(
      Object.entries(state.reference_fields)
        .map(([op, fields]) => [
          op,
          fields
            .split(",")
            .map((f) => f.trim())
            .filter(Boolean),
        ])
        .filter(([, fields]) => (fields as string[]).length > 0),
    ),
  };
}

export function BusinessCentralSetupDialog({
  onClose,
  reconnectAccount,
}: {
  onClose: () => void;
  reconnectAccount?: ConnectedAccount;
}) {
  const t = useTranslations("pages.vault.connectedAccounts.setup");
  const { connectBusinessCentral, updateBusinessCentral } = useConnectedAccounts("organization", {
    provider: "business_central",
  });
  const existing = reconnectAccount?.business_central;
  const [tenant, setTenant] = useState(existing?.tenant_id ?? "");
  const [environment, setEnvironment] = useState(existing?.environment ?? "Production");
  const [company, setCompany] = useState(existing?.company_id ?? "");
  const [clientId, setClientId] = useState(existing?.client_id ?? "");
  const [secret, setSecret] = useState("");
  const [label, setLabel] = useState(reconnectAccount?.label ?? "");
  const [write, setWrite] = useState(existing?.write ?? false);
  const [enabled, setEnabled] = useState(existing?.is_enabled ?? true);
  const [settings, setSettings] = useState<SettingsState>(() => initialSettings(reconnectAccount));
  const formId = useId();
  const pending = connectBusinessCentral.isPending || updateBusinessCentral.isPending;
  const number = (key: keyof Omit<SettingsState, "reference_fields">, labelKey: string) => (
    <div className="grid gap-2">
      <Label htmlFor={`bc-${key}`}>{t(labelKey)}</Label>
      <Input
        id={`bc-${key}`}
        type="number"
        min={0}
        value={settings[key]}
        onChange={(event) => setSettings({ ...settings, [key]: Number(event.target.value) })}
      />
    </div>
  );
  const text = (
    id: string,
    labelKey: string,
    value: string,
    set: (value: string) => void,
    type = "text",
  ) => (
    <div className="grid gap-2">
      <Label htmlFor={id}>{t(labelKey)}</Label>
      <Input
        id={id}
        type={type}
        required={type !== "text" || id !== "bc-label"}
        autoComplete={type === "password" ? "new-password" : "off"}
        disabled={Boolean(existing) && !secret && id !== "bc-label"}
        value={value}
        onChange={(event) => set(event.target.value)}
      />
    </div>
  );

  return (
    <ConnectedAccountDialog
      // i18n-exempt: a product's own name, written the same in every language
      title={t("title", { provider: "Business Central" })}
      description={t("businessCentral")}
      onClose={onClose}
      primaryAction={
        <Button type="submit" form={formId} disabled={pending}>
          {existing && !secret ? t("saveParameters") : t("connectDirect")}
        </Button>
      }
    >
      <form
        id={formId}
        className="grid gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          const done = {
            onSuccess: () => {
              setSecret("");
              onClose();
            },
          };
          if (existing && reconnectAccount && !secret) {
            updateBusinessCentral.mutate(
              {
                accountId: reconnectAccount.id,
                data: { write, is_enabled: enabled, label, settings: payloadSettings(settings) },
              },
              done,
            );
          } else {
            connectBusinessCentral.mutate(
              {
                credential: {
                  tenant_id: tenant,
                  environment,
                  company_id: company,
                  client_id: clientId,
                  client_secret: secret,
                },
                label,
                write,
                settings: payloadSettings(settings),
                ...(reconnectAccount ? { connection_id: reconnectAccount.id } : {}),
              },
              done,
            );
          }
        }}
      >
        {text("bc-tenant", "bcTenant", tenant, setTenant)}
        {text("bc-environment", "bcEnvironment", environment, setEnvironment)}
        {text("bc-company", "bcCompany", company, setCompany)}
        {text("bc-client", "bcClientId", clientId, setClientId)}
        <div className="grid gap-2">
          <Label htmlFor="bc-secret">{t("bcClientSecret")}</Label>
          <Input
            id="bc-secret"
            type="password"
            required={!existing}
            autoComplete="new-password"
            value={secret}
            onChange={(event) => setSecret(event.target.value)}
          />
        </div>
        {text("bc-label", "accountLabel", label, setLabel)}
        <div className="flex items-center gap-2">
          <Checkbox id="bc-write" checked={write} onCheckedChange={(v) => setWrite(v === true)} />
          <Label htmlFor="bc-write">{t("bcWrite")}</Label>
        </div>
        {existing && (
          <div className="flex items-center gap-2">
            <Checkbox
              id="bc-enabled"
              checked={enabled}
              onCheckedChange={(v) => setEnabled(v === true)}
            />
            <Label htmlFor="bc-enabled">{t("bcEnabled")}</Label>
          </div>
        )}
        <details className="grid gap-3">
          <summary className="cursor-pointer text-sm font-medium">{t("bcLimits")}</summary>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {number("request_timeout_seconds", "bcTimeout")}
            {number("read_retries", "bcReadRetries")}
            {number("max_attachment_bytes", "bcMaxAttachment")}
            {number("max_response_bytes", "bcMaxResponse")}
            {number("max_lines", "bcMaxLines")}
            {number("max_dimensions", "bcMaxDimensions")}
            {number("reference_top", "bcReferenceTop")}
            {number("max_reference_rows", "bcMaxReferenceRows")}
          </div>
          <div className="mt-3 grid gap-3">
            {REFERENCE_OPERATIONS.map((op) => (
              <div className="grid gap-2" key={op}>
                <Label htmlFor={`bc-fields-${op}`}>{op}</Label>
                <Input
                  id={`bc-fields-${op}`}
                  value={settings.reference_fields[op] ?? ""}
                  onChange={(event) =>
                    setSettings({
                      ...settings,
                      reference_fields: { ...settings.reference_fields, [op]: event.target.value },
                    })
                  }
                />
              </div>
            ))}
          </div>
        </details>
      </form>
    </ConnectedAccountDialog>
  );
}
