import { apiClient } from "@/lib/api-client";
import type {
  CatalogEntry,
  ExportPreview,
  InstallPlan,
  InstallReceipt,
  Listing,
  PublishAppRequest,
  UpdatePlan,
  UninstallReceipt,
  UpdateReceipt,
} from "@/types/marketplace";

export const marketplaceApi = {
  list: () => apiClient.get<CatalogEntry[]>("/marketplace/packages"),
  plan: (packageId: string) =>
    apiClient.get<InstallPlan>(`/marketplace/packages/${packageId}/plan`),
  install: (
    packageId: string,
    body: { fingerprint: string; model_profile_ids: Record<string, string>; include_seed: boolean },
  ) => apiClient.post<InstallReceipt>(`/marketplace/packages/${packageId}/install`, body),
};
