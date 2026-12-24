import { expect, it, vi } from "vitest";

import { apiClient } from "./api-client";
import { chooseOverviewAgent, moveOverviewChat, openOverview, readOverview } from "./overview-api";

vi.mock("./api-client", () => ({
  apiClient: {
    get: vi.fn().mockResolvedValue("page"),
    post: vi.fn().mockResolvedValue("page"),
    put: vi.fn().mockResolvedValue("page"),
  },
}));

it("reads, opens, chooses an agent and moves a chat", async () => {
  await expect(readOverview()).resolves.toBe("page");
  expect(apiClient.get).toHaveBeenCalledWith("/me/overview");
  await openOverview();
  expect(apiClient.post).toHaveBeenCalledWith("/me/overview/open", {});
  await chooseOverviewAgent("a1");
  expect(apiClient.put).toHaveBeenCalledWith("/me/overview/agent", { agent_id: "a1" });
  await expect(moveOverviewChat("c1", null)).resolves.toBeUndefined();
  expect(apiClient.put).toHaveBeenCalledWith("/me/overview/chats/c1/group", { group_id: null });
});
