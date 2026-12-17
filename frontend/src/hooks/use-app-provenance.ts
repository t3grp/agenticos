"use client";

import { useQuery } from "@tanstack/react-query";

import { marketplaceApi } from "@/lib/marketplace-api";
import type { AppProvenance } from "@/types/marketplace";

/** Installed marketplace apps and the objects each one owns, by resource id. */
export function useAppProvenance() {
  const query = useQuery({
    queryKey: ["marketplace", "provenance"],
    queryFn: marketplaceApi.provenance,
    retry: false,
    staleTime: 60_000,
  });
  // The endpoint answers a list; anything else (a stubbed client answering
  // `{}` for every route, as many component suites do) means no provenance
  // to show, not a crash on every card that carries the badge.
  const apps: AppProvenance[] = Array.isArray(query.data) ? query.data : [];
  const byResourceId = new Map<string, AppProvenance>();
  for (const app of apps) {
    for (const resource of Array.isArray(app.resources) ? app.resources : []) {
      byResourceId.set(resource.id, app);
    }
  }
  return { apps, byResourceId };
}
