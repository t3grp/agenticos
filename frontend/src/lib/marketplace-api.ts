import { apiClient } from "@/lib/api-client";
import type {
  AppProvenance,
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
  provenance: () => apiClient.get<AppProvenance[]>("/marketplace/provenance"),
  plan: (packageId: string) =>
    apiClient.get<InstallPlan>(`/marketplace/packages/${packageId}/plan`),
  install: (
    packageId: string,
    body: { fingerprint: string; model_profile_ids: Record<string, string>; include_seed: boolean },
  ) => apiClient.post<InstallReceipt>(`/marketplace/packages/${packageId}/install`, body),
  listings: () => apiClient.get<Listing[]>("/marketplace/listings"),
  previewPublish: (artifactId: string, body: PublishAppRequest) =>
    apiClient.post<ExportPreview>(`/marketplace/export/app/${artifactId}/preview`, body),
  publish: (artifactId: string, body: PublishAppRequest) =>
    apiClient.post<Listing>(`/marketplace/publish/app/${artifactId}`, body),
  updatePlan: (packageId: string) =>
    apiClient.get<UpdatePlan>(`/marketplace/packages/${packageId}/update-plan`),
  update: (
    packageId: string,
    body: {
      fingerprint: string;
      apply: string[];
      confirm_destructive: boolean;
      model_profile_ids: Record<string, string>;
    },
  ) => apiClient.post<UpdateReceipt>(`/marketplace/packages/${packageId}/update`, body),
  setListingState: (
    packageId: string,
    version: string,
    action: "unpublish" | "relist" | "revoke",
    reason: string,
  ) =>
    apiClient.post<Listing>(`/marketplace/listings/${packageId}/${version}/${action}`, {
      reason,
    }),
  uninstall: (packageId: string, confirmDeleteRows: boolean) =>
    apiClient.post<UninstallReceipt>(`/marketplace/packages/${packageId}/uninstall`, {
      confirm_delete_rows: confirmDeleteRows,
    }),
};
