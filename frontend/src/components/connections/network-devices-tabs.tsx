"use client";

import { useTranslations } from "next-intl";

import { ErrorState } from "@/components/states";
import { Skeleton, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui";
import { useUrlState } from "@/hooks/use-url-state";
import { usePermissions } from "@/hooks/use-permissions";
import { useSharedNetworkTargets } from "@/hooks/use-network-targets";
import { Perm } from "@/types/permissions";
import { NetworkConnections } from "./network-connections";
import { NetworkTargetAdmin } from "./network-target-admin";
import { SharedNetworkTargets } from "./network-target-shared";

type Tab = "devices" | "shared" | "admin";

/**
 * Devices & networks (#485): personal enrollment, services shared with the
 * caller, and - only for someone who can administer them - organization
 * services. The admin tab appears for a `networks:manage` scope of shared or
 * wider, or for a caller who can manage at least one shared target; anyone
 * else never sees it, and a stale `?tab=admin` link falls back to devices.
 */
export function NetworkDevicesTabs() {
  const t = useTranslations("networkConnections");
  const permissions = usePermissions();
  const [tabParam, setTab] = useUrlState("tab");
  const canView = permissions.can(Perm.networksView);
  const canUse = permissions.can(Perm.networksUse);
  const manageScope = permissions.scopeOf(Perm.networksManage);
  const shared = useSharedNetworkTargets(permissions.isLoaded && canUse);
  const canAdmin =
    manageScope === "shared" ||
    manageScope === "team" ||
    manageScope === "all" ||
    shared.targets.some((target) => target.can_manage);

  if (!permissions.isLoaded) return <Skeleton className="h-64 rounded-xl" />;
  if (!canView && !canUse) return <ErrorState description={t("accessDenied")} />;

  const allowed: Tab[] = [
    ...(canView ? (["devices"] as const) : []),
    ...(canUse ? (["shared"] as const) : []),
    ...(canAdmin && canView ? (["admin"] as const) : []),
  ];
  const tab: Tab = allowed.includes(tabParam as Tab) ? (tabParam as Tab) : allowed[0]!;

  return (
    <Tabs value={tab} onValueChange={(value) => setTab(value === "devices" ? null : value)}>
      <TabsList>
        {canView && (
          <TabsTrigger value="devices" data-tour="network-tab-devices">
            {t("tabs.myDevices")}
          </TabsTrigger>
        )}
        {canUse && (
          <TabsTrigger value="shared" data-tour="network-tab-shared">
            {t("tabs.sharedWithMe")}
          </TabsTrigger>
        )}
        {canAdmin && canView && (
          <TabsTrigger value="admin" data-tour="network-tab-admin">
            {t("tabs.orgAdmin")}
          </TabsTrigger>
        )}
      </TabsList>
      {canView && (
        <TabsContent value="devices" className="mt-4">
          <NetworkConnections />
        </TabsContent>
      )}
      {canUse && (
        <TabsContent value="shared" className="mt-4">
          <SharedNetworkTargets />
        </TabsContent>
      )}
      {canAdmin && canView && (
        <TabsContent value="admin" className="mt-4">
          <NetworkTargetAdmin />
        </TabsContent>
      )}
    </Tabs>
  );
}
