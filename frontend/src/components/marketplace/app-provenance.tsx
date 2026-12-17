"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { useAppProvenance } from "@/hooks/use-app-provenance";
import type { AppProvenance } from "@/types/marketplace";

const RESOURCE_HREF: Record<string, (id: string) => string> = {
  workflow: (id) => `/workflows/${id}`,
  table: (id) => `/tables/${id}`,
  agent: (id) => `/agents/${id}`,
  skill: (id) => `/skills/${id}`,
};

/** Badge naming the installed app this object supports, linking to it. */
export function AppProvenanceBadge({
  resourceId,
  relation,
}: {
  resourceId: string;
  relation: "supports" | "usedBy" | "partOf";
}) {
  const t = useTranslations("marketplace");
  const { byResourceId } = useAppProvenance();
  const app = byResourceId.get(resourceId);
  if (!app || app.app_id === resourceId) return null;
  const label =
    relation === "supports"
      ? t("supportsApp", { app: app.app_title })
      : relation === "usedBy"
        ? t("usedByApp", { app: app.app_title })
        : t("partOfApp", { app: app.app_title });
  return (
    <Link href={`/apps/${app.app_id}`} onClick={(event) => event.stopPropagation()}>
      <Badge variant="secondary">{label}</Badge>
    </Link>
  );
}

/**
 * Where an installed app came from, and its linked automations, tables,
 * agents and skills. The installed-from line stands even with nothing linked:
 * it is the provenance state of the page itself.
 */
export function AppLinkedObjects({ appId }: { appId: string }) {
  const t = useTranslations("marketplace");
  const { apps } = useAppProvenance();
  const app: AppProvenance | undefined = apps.find((item) => item.app_id === appId);
  if (!app) return null;
  const linked = app.resources.filter((resource) => resource.kind !== "app");
  const kindLabel = (kind: string) =>
    kind === "workflow"
      ? t("kindWorkflow")
      : kind === "table"
        ? t("kindTable")
        : kind === "agent"
          ? t("kindAgent")
          : kind === "skill"
            ? t("kindSkill")
            : t("kindApp");
  return (
    <section aria-label={t("linkedObjects")} className="space-y-2">
      <p className="text-muted-foreground text-sm">
        {t("installedFrom", { name: app.package_name })}
      </p>
      {linked.length > 0 && (
        <>
          <h2 className="text-sm font-medium">{t("linkedObjects")}</h2>
          <ul className="flex flex-wrap gap-2">
            {linked.map((resource) => (
              <li key={resource.id}>
                <Link href={RESOURCE_HREF[resource.kind]?.(resource.id) ?? "#"}>
                  <Badge variant="outline">
                    {kindLabel(resource.kind)}: {resource.name}
                  </Badge>
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
