"use client";

import { useMemo, useState } from "react";
import { Copy, ExternalLink, Globe, PlugZap } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { ErrorState } from "@/components/states";
import { Badge, Button, ListCard, ListCardEmpty, Skeleton } from "@/components/ui";
import { useNetworkConnections } from "@/hooks/use-network-connections";
import { useSharedNetworkTargets } from "@/hooks/use-network-targets";
import { getErrorMessage } from "@/lib/api-error";
import type { NetworkConnection, NetworkTarget } from "@/types/network-connections";

type ProbeState =
  | { kind: "reachable"; status: number | null; latency: number }
  | { kind: "unreachable"; latency: number }
  | { kind: "failed"; message: string };

const PROBEABLE = new Set(["http", "https", "mcp"]);
const HOSTNAME = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/i;

/**
 * The browser-openable address of an HTTPS target, or null.
 *
 * Decision: offer Open only where the URL is provably the pinned service -
 * https, the `open` action allowed, a plain DNS name (no userinfo, port or
 * path smuggled through it) and a path prefix that cannot climb out. The
 * tailnet name resolves only on a device joined to that tailnet, which the
 * label and note say; Test, which runs server-side, is the reliable check.
 */
export function networkTargetOpenUrl(target: NetworkTarget): string | null {
  if (target.service_type !== "https" || !target.allowed_actions.includes("open")) return null;
  if (!target.dns_name || !HOSTNAME.test(target.dns_name)) return null;
  const path = target.path_prefix ?? "/";
  if (!path.startsWith("/") || path.startsWith("//") || path.includes("..") || path.includes("\\"))
    return null;
  const url = new URL(`https://${target.dns_name}:${target.port}${path}`);
  return url.protocol === "https:" && url.hostname === target.dns_name.toLowerCase()
    ? url.toString()
    : null;
}

function TargetCard({
  target,
  connection,
  onProbe,
}: {
  target: NetworkTarget;
  connection: NetworkConnection | undefined;
  onProbe: (targetId: string) => Promise<{ reachable: boolean; status: number | null }>;
}) {
  const t = useTranslations("networkConnections");
  const tErrors = useTranslations("errors");
  const [probe, setProbe] = useState<ProbeState | null>(null);
  const [testing, setTesting] = useState(false);
  const peer = connection?.peers?.find((item) => item.id === target.peer_id);
  const openUrl = networkTargetOpenUrl(target);
  const canProbe =
    target.can_use &&
    target.allowed_actions.includes("probe") &&
    PROBEABLE.has(target.service_type);

  async function runProbe() {
    setTesting(true);
    const started = performance.now();
    try {
      const result = await onProbe(target.id);
      const latency = Math.round(performance.now() - started);
      setProbe(
        result.reachable
          ? { kind: "reachable", status: result.status, latency }
          : { kind: "unreachable", latency },
      );
    } catch (caught) {
      setProbe({ kind: "failed", message: getErrorMessage(caught, tErrors) });
    } finally {
      setTesting(false);
    }
  }

  async function copyId() {
    try {
      await navigator.clipboard.writeText(target.id);
      toast.success(t("shared.copied"));
    } catch {
      toast.error(t("shared.copyFailed"));
    }
  }

  return (
    <article className="border-border min-w-0 space-y-3 rounded-xl border p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <h3 className="text-sm font-medium break-words">{target.label}</h3>
          <p className="text-muted-foreground text-xs break-all">
            {target.hostname}
            {target.dns_name ? ` · ${target.dns_name}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Badge variant="outline">
            {t("shared.serviceBadge", {
              service: target.service_type.toUpperCase(),
              port: target.port,
            })}
          </Badge>
          {peer ? (
            <Badge variant={peer.online ? "success" : "secondary"}>
              {t(peer.online ? "peers.online" : "peers.offline")}
            </Badge>
          ) : connection ? (
            <Badge variant="secondary">
              {t("shared.connectionState", {
                state: t(`status.auth.${connection.auth_state}`),
              })}
            </Badge>
          ) : (
            <Badge variant="secondary">{t("shared.stateUnknown")}</Badge>
          )}
        </div>
      </div>

      <p className="flex flex-wrap items-center gap-1.5 text-xs">
        <span className="text-muted-foreground">{t("shared.actionsLabel")}</span>
        {target.allowed_actions.map((action) => (
          <Badge key={action} variant="secondary">
            {t(`shared.action.${action}`)}
          </Badge>
        ))}
      </p>

      {probe && (
        <p
          role="status"
          className={
            probe.kind === "reachable"
              ? "bg-muted rounded-lg p-3 text-sm text-green-700 dark:text-green-400"
              : "bg-muted text-destructive rounded-lg p-3 text-sm"
          }
        >
          {probe.kind === "reachable"
            ? probe.status === null
              ? t("shared.probeReachableNoStatus", { latency: probe.latency })
              : t("shared.probeReachable", { status: probe.status, latency: probe.latency })
            : probe.kind === "unreachable"
              ? t("shared.probeUnreachable", { latency: probe.latency })
              : t("shared.probeFailed", { message: probe.message })}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {canProbe && (
          <Button variant="outline" size="sm" disabled={testing} onClick={() => void runProbe()}>
            <PlugZap aria-hidden />
            {testing ? t("shared.testing") : t("shared.test")}
          </Button>
        )}
        {target.can_use && !PROBEABLE.has(target.service_type) && (
          <span className="text-muted-foreground text-xs">{t("shared.probeUnsupported")}</span>
        )}
        {target.can_use &&
          PROBEABLE.has(target.service_type) &&
          !target.allowed_actions.includes("probe") && (
            <span className="text-muted-foreground text-xs">{t("shared.probeNotAllowed")}</span>
          )}
        {openUrl && (
          <Button asChild variant="outline" size="sm">
            <a href={openUrl} target="_blank" rel="noopener noreferrer">
              <ExternalLink aria-hidden />
              {t("shared.openTailnet")}
            </a>
          </Button>
        )}
        <Button variant="ghost" size="sm" onClick={() => void copyId()}>
          <Copy aria-hidden />
          {t("shared.copyId")}
        </Button>
      </div>
      {openUrl && <p className="text-muted-foreground text-xs">{t("shared.openNote")}</p>}
    </article>
  );
}

/** Targets shared with the caller, grouped by their connection (#485). */
export function SharedNetworkTargets() {
  const t = useTranslations("networkConnections");
  const tErrors = useTranslations("errors");
  const shared = useSharedNetworkTargets(true);
  // Connection names and peer presence for the headings; a target whose
  // connection the caller cannot list still renders under a fallback heading.
  const connections = useNetworkConnections({ limit: 100 });
  const byId = useMemo(
    () => new Map(connections.connections.map((item) => [item.id, item])),
    [connections.connections],
  );
  const groups = useMemo(() => {
    const grouped = new Map<string, NetworkTarget[]>();
    for (const target of shared.targets) {
      const list = grouped.get(target.connection_id) ?? [];
      list.push(target);
      grouped.set(target.connection_id, list);
    }
    return [...grouped.entries()];
  }, [shared.targets]);

  if (shared.isLoading) return <Skeleton className="h-64 rounded-xl" />;
  if (shared.error) {
    return (
      <div className="space-y-3">
        <ErrorState description={getErrorMessage(shared.error, tErrors)} />
        <Button variant="outline" onClick={() => void shared.refresh()}>
          {t("retry")}
        </Button>
      </div>
    );
  }

  return (
    <ListCard
      fill
      namedByPage
      title={t("shared.title")}
      counted={t("shared.count", { count: shared.total })}
      contentClassName="space-y-5 p-4"
      data-tour="network-shared-targets"
    >
      <p className="text-muted-foreground text-sm">{t("shared.description")}</p>
      {shared.targets.length === 0 ? (
        <ListCardEmpty
          icon={Globe}
          title={t("shared.emptyTitle")}
          description={t("shared.emptyDescription")}
        />
      ) : (
        groups.map(([connectionId, targets]) => (
          <section key={connectionId} className="space-y-3">
            <h2 className="text-sm font-medium">
              {byId.get(connectionId)?.name ?? t("shared.groupUnknown")}
            </h2>
            <ul className="grid gap-3 md:grid-cols-2">
              {targets.map((target) => (
                <li key={target.id}>
                  <TargetCard
                    target={target}
                    connection={byId.get(connectionId)}
                    onProbe={shared.probe}
                  />
                </li>
              ))}
            </ul>
          </section>
        ))
      )}
    </ListCard>
  );
}
