"use client";

import { useState, type FormEvent } from "react";
import { useTranslations } from "next-intl";

import {
  Button,
  Checkbox,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
} from "@/components/ui";
import { useNetworkPeers } from "@/hooks/use-network-connections";
import { getErrorMessage } from "@/lib/api-error";
import {
  NETWORK_TARGET_ACTIONS,
  type NetworkConnection,
  type NetworkConnectionScopeKey,
  type NetworkServiceType,
  type NetworkTargetAction,
  type NetworkTargetCreateInput,
} from "@/types/network-connections";

const SERVICES: readonly NetworkServiceType[] = [
  "http",
  "https",
  "mcp",
  "ssh",
  "sftp",
  "smb",
  "tcp",
];
const DEFAULT_PORT: Record<NetworkServiceType, number> = {
  http: 80,
  https: 443,
  mcp: 443,
  ssh: 22,
  sftp: 22,
  smb: 445,
  tcp: 8080,
};
const PATH_SERVICES = new Set<NetworkServiceType>(["http", "https", "mcp", "sftp", "smb"]);

/**
 * Name one service on one peer (#485). The peer is picked from the
 * connection's known peers, never typed: the server snapshots hostname and
 * DNS name from that list, and admission rechecks the device is still there.
 */
export function NetworkTargetCreateForm({
  connection,
  scope,
  saving,
  onCreate,
  onCancel,
}: {
  connection: NetworkConnection;
  scope: NetworkConnectionScopeKey | null;
  saving: boolean;
  onCreate: (input: NetworkTargetCreateInput) => Promise<void>;
  onCancel: () => void;
}) {
  const t = useTranslations("networkConnections");
  const tErrors = useTranslations("errors");
  const peers = useNetworkPeers(connection.id, scope, true);
  const [peerId, setPeerId] = useState("");
  const [label, setLabel] = useState("");
  const [service, setService] = useState<NetworkServiceType>("https");
  const [port, setPort] = useState(String(DEFAULT_PORT.https));
  const [pathPrefix, setPathPrefix] = useState("");
  const [actions, setActions] = useState<NetworkTargetAction[]>(["probe"]);
  const [error, setError] = useState<string | null>(null);
  const idPrefix = `network-target-${connection.id}`;

  function changeService(next: NetworkServiceType) {
    setService(next);
    setPort(String(DEFAULT_PORT[next]));
    setActions((current) =>
      current.filter((action) => NETWORK_TARGET_ACTIONS[next].includes(action)),
    );
    if (!PATH_SERVICES.has(next)) setPathPrefix("");
  }

  function toggleAction(action: NetworkTargetAction, checked: boolean) {
    setActions((current) =>
      checked ? [...current, action] : current.filter((item) => item !== action),
    );
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const peer = peers.data?.items.find((item) => item.id === peerId);
    const portNumber = Number(port);
    const path = pathPrefix.trim();
    const problem = !peer
      ? t("admin.form.peerRequired")
      : !label.trim()
        ? t("admin.form.labelRequired")
        : !Number.isInteger(portNumber) || portNumber < 1 || portNumber > 65535
          ? t("admin.form.portInvalid")
          : path && (!path.startsWith("/") || path.includes(".."))
            ? t("admin.form.pathInvalid")
            : actions.length === 0
              ? t("admin.form.actionsRequired")
              : null;
    if (problem || !peer) {
      setError(problem);
      return;
    }
    setError(null);
    try {
      await onCreate({
        peer_id: peer.id,
        hostname: peer.hostname,
        dns_name: peer.dns_name,
        service_type: service,
        port: portNumber,
        path_prefix: PATH_SERVICES.has(service) && path ? path : null,
        allowed_actions: NETWORK_TARGET_ACTIONS[service].filter((action) =>
          actions.includes(action),
        ),
        label: label.trim(),
      });
    } catch (caught) {
      setError(getErrorMessage(caught, tErrors));
    }
  }

  return (
    <form
      className="border-border space-y-4 rounded-xl border p-4"
      onSubmit={(event) => void submit(event)}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-2">
          <Label htmlFor={`${idPrefix}-peer`}>{t("admin.form.peer")}</Label>
          {peers.isLoading ? (
            <Skeleton className="h-10 rounded-md" />
          ) : (
            <Select value={peerId || undefined} onValueChange={setPeerId}>
              <SelectTrigger id={`${idPrefix}-peer`} className="w-full">
                <SelectValue placeholder={t("admin.form.peerPlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {(peers.data?.items ?? []).map((peer) => (
                  <SelectItem key={peer.id} value={peer.id}>
                    <span>{peer.hostname}</span>
                    <span className="text-muted-foreground">
                      {t(peer.online ? "peers.online" : "peers.offline")}
                    </span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          {peers.error && (
            <p role="alert" className="text-destructive text-sm">
              {getErrorMessage(peers.error, tErrors)}
            </p>
          )}
          {peers.data?.items.length === 0 && (
            <p className="text-muted-foreground text-sm">{t("admin.form.peersEmpty")}</p>
          )}
        </div>
        <div className="space-y-2">
          <Label htmlFor={`${idPrefix}-label`}>{t("admin.form.label")}</Label>
          <Input
            id={`${idPrefix}-label`}
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            placeholder={t("admin.form.labelPlaceholder")}
            maxLength={120}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor={`${idPrefix}-service`}>{t("admin.form.service")}</Label>
          <Select
            value={service}
            onValueChange={(value) => changeService(value as NetworkServiceType)}
          >
            <SelectTrigger id={`${idPrefix}-service`} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {SERVICES.map((item) => (
                <SelectItem key={item} value={item}>
                  {item.toUpperCase()}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-2">
          <Label htmlFor={`${idPrefix}-port`}>{t("admin.form.port")}</Label>
          <Input
            id={`${idPrefix}-port`}
            type="number"
            min={1}
            max={65535}
            value={port}
            onChange={(event) => setPort(event.target.value)}
          />
        </div>
        {PATH_SERVICES.has(service) && (
          <div className="space-y-2 sm:col-span-2">
            <Label htmlFor={`${idPrefix}-path`}>{t("admin.form.pathPrefix")}</Label>
            <Input
              id={`${idPrefix}-path`}
              value={pathPrefix}
              onChange={(event) => setPathPrefix(event.target.value)}
              // i18n-exempt: an example path prefix, not copy
              placeholder="/api"
              maxLength={512}
            />
            <p className="text-muted-foreground text-xs">{t("admin.form.pathHint")}</p>
          </div>
        )}
      </div>

      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">{t("admin.form.actions")}</legend>
        <div className="flex flex-wrap gap-4">
          {NETWORK_TARGET_ACTIONS[service].map((action) => (
            <span key={action} className="flex items-center gap-2">
              <Checkbox
                id={`${idPrefix}-action-${action}`}
                checked={actions.includes(action)}
                onCheckedChange={(checked) => toggleAction(action, checked === true)}
              />
              <Label htmlFor={`${idPrefix}-action-${action}`}>{t(`shared.action.${action}`)}</Label>
            </span>
          ))}
        </div>
      </fieldset>

      {error && (
        <p role="alert" className="text-destructive text-sm">
          {error}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" loading={saving}>
          {t("admin.form.submit")}
        </Button>
        <Button type="button" variant="outline" onClick={onCancel} disabled={saving}>
          {t("cancel")}
        </Button>
      </div>
    </form>
  );
}
