import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "@/lib/api-client";
import { marketplaceApi } from "./marketplace-api";

vi.mock("@/lib/api-client", () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}));

const get = vi.mocked(apiClient.get);
const post = vi.mocked(apiClient.post);

beforeEach(() => {
  vi.clearAllMocks();
  get.mockResolvedValue({} as never);
  post.mockResolvedValue({} as never);
});

describe("marketplaceApi", () => {
  it("reads the catalog, a package's plans and the caller's listings", async () => {
    await marketplaceApi.list();
    await marketplaceApi.provenance();
    await marketplaceApi.plan("pkg-1");
    await marketplaceApi.listings();
    await marketplaceApi.updatePlan("pkg-1");

    expect(get.mock.calls.map(([url]) => url)).toEqual([
      "/marketplace/packages",
      "/marketplace/provenance",
      "/marketplace/packages/pkg-1/plan",
      "/marketplace/listings",
      "/marketplace/packages/pkg-1/update-plan",
    ]);
  });

  it("installs and updates with the fingerprint the plan was read at", async () => {
    const install = { fingerprint: "fp", model_profile_ids: { m: "p1" }, include_seed: true };
    await marketplaceApi.install("pkg-1", install);
    const update = {
      fingerprint: "fp2",
      apply: ["agent:a"],
      confirm_destructive: false,
      model_profile_ids: {},
    };
    await marketplaceApi.update("pkg-1", update);

    expect(post).toHaveBeenCalledWith("/marketplace/packages/pkg-1/install", install);
    expect(post).toHaveBeenCalledWith("/marketplace/packages/pkg-1/update", update);
  });

  it("previews, publishes and changes a listing's state with its reason", async () => {
    const body = { name: "App" } as never;
    await marketplaceApi.previewPublish("art-1", body);
    await marketplaceApi.publish("art-1", body);
    await marketplaceApi.setListingState("pkg-1", "1.2.0", "unpublish", "broken");

    expect(post).toHaveBeenCalledWith("/marketplace/export/app/art-1/preview", body);
    expect(post).toHaveBeenCalledWith("/marketplace/publish/app/art-1", body);
    expect(post).toHaveBeenCalledWith("/marketplace/listings/pkg-1/1.2.0/unpublish", {
      reason: "broken",
    });
  });

  it("uninstalls, saying whether rows the package created go too", async () => {
    await marketplaceApi.uninstall("pkg-1", true);

    expect(post).toHaveBeenCalledWith("/marketplace/packages/pkg-1/uninstall", {
      confirm_delete_rows: true,
    });
  });
});
