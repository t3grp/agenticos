"use client";

import { ErrorState } from "@/components/states";
import { getErrorMessage } from "@/lib/api-error";
import { Cog } from "lucide-react";
import { useTranslations } from "next-intl";

import { useConnectedAccounts, type IntegrationProvider } from "@/hooks/use-connected-accounts";
import {
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui";
import { SchemaForm } from "@/components/agents/schema-form";
import { DriveFolderPicker } from "@/components/rag/drive-folder-picker";
import type { ConnectorInfo, SyncSourceCreate } from "@/lib/rag-api";

export function ConfigureStep({
  connector,
  form,
  setForm,
  errors,
}: {
  connector: ConnectorInfo;
  form: SyncSourceCreate;
  setForm: React.Dispatch<React.SetStateAction<SyncSourceCreate>>;
  /**
   * What the server said about individual config fields, by field name.
   *
   * The connector is what decides whether a folder id is a folder id, and it
   * answers about the field. Announcing that in a toast over a step holding
   * four inputs puts it where it cannot be acted on (#897).
   */
  errors?: Readonly<Record<string, string>>;
}) {
  const t = useTranslations("rag");
  const provider: IntegrationProvider | undefined =
    connector.type === "gdrive"
      ? "google"
      : connector.type === "sharepoint"
        ? "microsoft"
        : connector.type === "slack"
          ? "slack"
          : connector.type === "odoo"
            ? "odoo"
            : undefined;
  const schema = provider
    ? {
        ...connector.config_schema,
        properties: Object.fromEntries(
          Object.entries(connector.config_schema.properties ?? {}).filter(
            ([key]) => key !== "connection_id",
          ),
        ),
      }
    : connector.config_schema;
  const hasFields = Object.keys(connector.config_schema.properties ?? {}).length > 0;

  if (!hasFields) {
    return (
      <div className="border-foreground/10 bg-foreground/[0.03] rounded-xl border p-5 text-center">
        <Cog className="text-muted-foreground mx-auto h-6 w-6" />
        <p className="text-foreground/70 mt-3 text-sm">
          {t.rich("configureNoneNeeded", {
            name: connector.name,
            emphasis: (chunks) => <span className="text-foreground font-medium">{chunks}</span>,
          })}
        </p>
      </div>
    );
  }

  // A Drive source read through a connected account browses for its folder, so
  // the id is picked rather than typed. A service account cannot browse anybody's
  // Drive, so it keeps the typed id the schema draws.
  const driveAccount = connector.type === "gdrive" ? form.connected_account_id : null;
  if (driveAccount) {
    return (
      <div className="space-y-4">
        <DriveFolderPicker
          account={driveAccount}
          value={typeof form.config.folder_id === "string" ? form.config.folder_id : ""}
          onSelect={(folderId) =>
            setForm((f) => ({ ...f, config: { ...f.config, folder_id: folderId } }))
          }
          error={errors?.folder_id}
        />
        <SchemaForm
          schema={connector.config_schema}
          value={form.config}
          onChange={(config) => setForm((f) => ({ ...f, config }))}
          idPrefix="cfg"
          errors={errors}
          hiddenFields={["folder_id"]}
        />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <p className="text-foreground/65 text-sm">
        {t.rich("configureRequiredFields", {
          name: connector.name,
          // Muted to match the asterisk SchemaForm actually draws beside a
          // required field; a red one here would promise a mark the fields below
          // do not wear.
          required: (chunks) => <span className="text-muted-foreground">{chunks}</span>,
        })}
      </p>
      {connector.type === "gdrive" && (
        <p className="text-muted-foreground text-sm">{t("driveFolderIdHint")}</p>
      )}
      {connector.type === "smb" && (
        <section
          aria-labelledby="smb-setup-title"
          className="border-foreground/10 rounded-xl border p-4 text-sm"
        >
          <h3 id="smb-setup-title" className="font-medium">
            {t("smbSetupTitle")}
          </h3>
          <ul className="mt-2 list-disc space-y-2 pl-5">
            <li>{t("smbDedicatedAccount")}</li>
            <li>{t("smbServerLinks")}</li>
            <li>{t("smbWholeShare")}</li>
            <li>{t("smbConnectChecks")}</li>
          </ul>
        </section>
      )}
      {provider && (
        <ConnectedSourceAccount
          provider={provider}
          value={typeof form.config.connection_id === "string" ? form.config.connection_id : ""}
          onChange={(id) =>
            setForm((current) => ({
              ...current,
              secret_id: null,
              config: { ...current.config, connection_id: id || null },
            }))
          }
        />
      )}
      <SchemaForm
        schema={schema}
        value={form.config}
        onChange={(config) => setForm((f) => ({ ...f, config }))}
        idPrefix="cfg"
        errors={errors}
      />
    </div>
  );
}

function ConnectedSourceAccount({
  provider,
  value,
  onChange,
}: {
  provider: IntegrationProvider;
  value: string;
  onChange: (id: string) => void;
}) {
  const t = useTranslations("rag");
  const tErrors = useTranslations("errors");
  const { accounts, isLoading, error } = useConnectedAccounts("organization", { provider });
  if (error) return <ErrorState description={getErrorMessage(error, tErrors)} />;
  return (
    <div className="grid gap-2">
      <Label htmlFor="source-connected-account">{t("connectedAccount")}</Label>
      <Select
        disabled={isLoading}
        value={value || "none"}
        onValueChange={(id) => onChange(id === "none" ? "" : id)}
      >
        <SelectTrigger id="source-connected-account">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="none">{t("useVaultCredential")}</SelectItem>
          {accounts.map((account) => (
            <SelectItem key={account.id} value={account.id}>
              {account.label || account.email}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
