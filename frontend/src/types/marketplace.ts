export interface MarketplaceRequirements {
  connections: { key: string; catalog_key: string; tools: string[]; scope: string }[];
  secrets: { key: string; kind: string; label: string }[];
  models: {
    key: string;
    label: string;
    provider?: string | null;
    model?: string | null;
    vision: boolean;
  }[];
  permissions: string[];
}

export interface CatalogEntry {
  id: string;
  name: string;
  version: string;
  publisher: string;
  summary: string;
  category: string;
  license: string;
  attribution: string;
  contents: string[];
  requirements: MarketplaceRequirements;
  manifest_sha256: string;
  installed: boolean;
  state: string;
  state_reason: string | null;
  installed_version: string | null;
  update_available: boolean;
}

export interface InstallPlan {
  package_id: string;
  version: string;
  manifest_sha256: string;
  created: string[];
  requirements: MarketplaceRequirements;
  permissions: string[];
  seed_rows: number;
  fingerprint: string;
}

export interface InstallReceipt {
  package_id: string;
  version: string;
  manifest_sha256: string;
  resources: { key: string; kind: string; id: string; name: string }[];
  app_id: string | null;
  notes: string[];
  replayed: boolean;
}

export interface Listing {
  package_id: string;
  name: string;
  version: string;
  state: string;
  publisher: string;
  manifest_sha256: string;
  state_reason: string | null;
}

export interface PublishAppRequest {
  package_id: string;
  version: string;
  publisher_name: string;
  attested: boolean;
  summary: string;
  category: string;
  license: string;
  attribution: string;
}

export interface ExportPreview {
  package_id: string;
  version: string;
  manifest_sha256: string;
  resources: string[];
  free_text_fields: string[];
  external_urls: string[];
  secret_findings: string[];
  requirements: MarketplaceRequirements;
}

export interface UpdateResourceDiff {
  key: string;
  kind: string;
  change: string;
  edited: boolean;
  destructive: boolean;
  details: string[];
}

export interface UpdatePlan {
  package_id: string;
  installed_version: string;
  target_version: string;
  manifest_sha256: string;
  resources: UpdateResourceDiff[];
  requirement_changes: string[];
  fingerprint: string;
}

export interface UpdateReceipt {
  package_id: string;
  from_version: string;
  to_version: string;
  applied: string[];
  kept: string[];
  notes: string[];
}

export interface UninstallReceipt {
  package_id: string;
  version: string;
  removed: string[];
  kept: string[];
  rows_kept: number;
  notes: string[];
}

export interface AppProvenance {
  package_id: string;
  package_name: string;
  app_id: string;
  app_title: string;
  resources: { key: string; kind: string; id: string; name: string }[];
}
