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
  const byResourceId = new Map<string, AppProvenance>();
  for (const app of query.data ?? []) {
    for (const resource of app.resources) byResourceId.set(resource.id, app);
  }
  return { apps: query.data ?? [], byResourceId };
}
