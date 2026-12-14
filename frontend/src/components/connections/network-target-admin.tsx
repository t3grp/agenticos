"use client";

import { useState } from "react";
import { Plus, Share2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { ErrorState } from "@/components/states";
import { Badge, Button, ListCard, ListCardEmpty, Skeleton } from "@/components/ui";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useNetworkConnections } from "@/hooks/use-network-connections";
import { useConnectionNetworkTargets } from "@/hooks/use-network-targets";
import { getErrorMessage } from "@/lib/api-error";
import type {
  NetworkConnection,
  NetworkConnectionScopeKey,
  NetworkTarget,
} from "@/types/network-connections";
import { NetworkConnectionStatus } from "./network-connection-status";
import { NetworkShareDialog } from "./network-share-dialog";
import { NetworkTargetCreateForm } from "./network-target-create-form";

type ShareRequest =
  | { resourceType: "network_connection"; resourceId: string; name: string; canManage: boolean }
  | { resourceType: "network_target"; resourceId: string; name: string; canManage: boolean };

function ConnectionAdmin({
  connection,
  scope,
  onShare,
}: {
  connection: NetworkConnection;
  scope: NetworkConnectionScopeKey | null;
  onShare: (request: ShareRequest) => void;
}) {
  const t = useTranslations("networkConnections");
  const tErrors = useTranslations("errors");
  const targets = useConnectionNetworkTargets(connection.id, true);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<NetworkTarget | null>(null);

  async function remove(target: NetworkTarget) {
    try {
      await targets.remove(target.id);
      toast.success(t("success.targetDeleted"));
      setDeleting(null);
    } catch (caught) {
      toast.error(getErrorMessage(caught, tErrors));
    }
  }

  return (
    <section className="border-border space-y-3 rounded-xl border p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <h3 className="text-sm font-medium break-words">{connection.name}</h3>
          <p className="text-muted-foreground text-xs">
            {t(`scope.${connection.scope}`)}
            {connection.tailnet_name ? ` · ${connection.tailnet_name}` : ""}
          </p>
        </div>
        <NetworkConnectionStatus connection={connection} />
      </div>

      <div className="flex flex-wrap gap-2">
        {connection.can_manage && (
          <>
            <Button
              variant="outline"
              size="sm"
              onClick={() =>
                onShare({
                  resourceType: "network_connection",
                  resourceId: connection.id,
                  name: connection.name,
                  canManage: connection.can_manage,
                })
              }
            >
              <Share2 aria-hidden />
              {t("admin.shareConnection")}
            </Button>
            {!creating && (
              <Button size="sm" onClick={() => setCreating(true)}>
                <Plus aria-hidden />
                {t("admin.addTarget")}
              </Button>
            )}
          </>
        )}
      </div>

      {creating && (
        <NetworkTargetCreateForm
          connection={connection}
          scope={scope}
          saving={targets.isCreating}
          onCancel={() => setCreating(false)}
          onCreate={async (input) => {
            await targets.create(input);
            toast.success(t("success.targetCreated"));
            setCreating(false);
          }}
        />
      )}

      <h4 className="text-sm font-medium">{t("admin.targetsTitle")}</h4>
      {targets.isLoading && <Skeleton className="h-24 rounded-lg" />}
      {targets.error && (
        <div className="space-y-2">
          <p role="alert" className="text-destructive text-sm">
            {getErrorMessage(targets.error, tErrors)}
          </p>
          <Button variant="outline" size="sm" onClick={() => void targets.refresh()}>
            {t("retry")}
          </Button>
        </div>
      )}
      {!targets.isLoading && !targets.error && targets.targets.length === 0 && (
        <p className="text-muted-foreground text-sm">{t("admin.noTargets")}</p>
      )}
      {targets.targets.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[36rem] text-left text-sm">
            <thead>
              <tr className="text-muted-foreground border-border border-b text-xs">
                <th className="py-2 pr-3 font-medium">{t("admin.columnLabel")}</th>
                <th className="py-2 pr-3 font-medium">{t("admin.columnHost")}</th>
                <th className="py-2 pr-3 font-medium">{t("admin.columnEndpoint")}</th>
                <th className="py-2 pr-3 font-medium">{t("admin.columnActions")}</th>
                <th className="py-2 pr-3 font-medium">{t("admin.columnVisibility")}</th>
                <th className="py-2 font-medium">
                  <span className="sr-only">{t("admin.columnActions")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {targets.targets.map((target) => (
                <tr key={target.id} className="border-border border-b last:border-0">
                  <td className="py-2 pr-3 font-medium break-words">{target.label}</td>
                  <td className="py-2 pr-3 break-all">{target.hostname}</td>
                  <td className="py-2 pr-3">
                    <Badge variant="outline">
                      {t("shared.serviceBadge", {
                        service: target.service_type.toUpperCase(),
                        port: target.port,
                      })}
                    </Badge>
                    {target.path_prefix && (
                      <span className="text-muted-foreground ml-2 text-xs break-all">
                        {target.path_prefix}
                      </span>
                    )}
                  </td>
                  <td className="py-2 pr-3">
                    <span className="flex flex-wrap gap-1">
                      {target.allowed_actions.map((action) => (
                        <Badge key={action} variant="secondary">
                          {t(`shared.action.${action}`)}
                        </Badge>
                      ))}
                    </span>
                  </td>
                  <td className="py-2 pr-3">{t(`admin.visibility.${target.visibility}`)}</td>
                  <td className="py-2">
                    {target.can_manage && (
                      <span className="flex justify-end gap-1">
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={t("admin.shareTargetNamed", { label: target.label })}
                          onClick={() =>
                            onShare({
                              resourceType: "network_target",
                              resourceId: target.id,
                              name: target.label,
                              canManage: target.can_manage,
                            })
                          }
                        >
                          <Share2 aria-hidden />
                          {t("admin.shareTarget")}
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={t("admin.deleteTargetNamed", { label: target.label })}
                          onClick={() => setDeleting(target)}
                        >
                          <Trash2 aria-hidden />
                          {t("admin.deleteTarget")}
                        </Button>
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {deleting && (
        <ConfirmDialog
          open
          onOpenChange={(open) => {
            if (!open) setDeleting(null);
          }}
          title={t("admin.deleteTitle", { label: deleting.label })}
          description={t("admin.deleteDescription")}
          confirmLabel={t("admin.deleteTarget")}
          destructive
          loading={targets.isRemoving}
          onConfirm={() => void remove(deleting)}
        />
      )}
    </section>
  );
}

/**
 * Organization administration for shared targets (#485): org connections,
 * their named services, and sharing for both. Personal connections cannot
 * hold targets, so they never appear here.
 */
export function NetworkTargetAdmin() {
  const t = useTranslations("networkConnections");
  const tErrors = useTranslations("errors");
  const api = useNetworkConnections({ limit: 100 });
  const [share, setShare] = useState<ShareRequest | null>(null);
  const orgConnections = api.connections.filter((item) => item.scope === "org");

  if (api.isLoading) return <Skeleton className="h-64 rounded-xl" />;
  if (api.error) {
    return (
      <div className="space-y-3">
        <ErrorState description={getErrorMessage(api.error, tErrors)} />
        <Button variant="outline" onClick={() => void api.refresh()}>
          {t("retry")}
        </Button>
      </div>
    );
  }

  return (
    <ListCard
      fill
      namedByPage
      title={t("admin.title")}
      counted={t("list.count", { count: orgConnections.length })}
      contentClassName="space-y-4 p-4"
      data-tour="network-target-admin"
    >
      <p className="text-muted-foreground text-sm">{t("admin.description")}</p>
      {orgConnections.length === 0 ? (
        <ListCardEmpty
          icon={Share2}
          title={t("admin.emptyTitle")}
          description={t("admin.emptyDescription")}
        />
      ) : (
        orgConnections.map((connection) => (
          <ConnectionAdmin
            key={connection.id}
            connection={connection}
            scope={api.scope}
            onShare={setShare}
          />
        ))
      )}
      {share && (
        <NetworkShareDialog
          resourceType={share.resourceType}
          resourceId={share.resourceId}
          name={share.name}
          canManage={share.canManage}
          onOpenChange={(open) => {
            if (!open) setShare(null);
          }}
        />
      )}
    </ListCard>
  );
}
