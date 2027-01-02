/**
 * The person's Overview page: one ongoing chat with an agent beside their work in groups.
 *
 * Reading it changes nothing. `openOverview` says the person is on the page, which
 * starts the ongoing chat the first time and asks the server to look for news.
 */

import type { ConversationAgent } from "@/types";
import { apiClient } from "./api-client";

export type OverviewStatus = "needs_you" | "stopped" | "working" | "open" | "done";

export interface OverviewItem {
  conversation_id: string;
  title: string | null;
  status: OverviewStatus;
  waiting_for: "approval" | "answer" | null;
  /** Opened for a delegated task, rather than started as a chat. */
  is_task: boolean;
  group_id: string | null;
  agents: ConversationAgent[];
  active_at: string;
}

export interface OverviewGroup {
  id: string;
  name: string;
  /** One sentence on what holds the group together. */
  reason: string;
}

export interface Overview {
  /** Whether this organization turned the Captain surface on. */
  captain_enabled: boolean;
  /** The agent the person talks to here; null when they may run none yet. */
  agent_id: string | null;
  conversation_id: string | null;
  /** `off` where the organization has proactivity off, `opted_out` where the person has. */
  sorting: "on" | "off" | "opted_out";
  groups: OverviewGroup[];
  items: OverviewItem[];
}

const ROOT = "/me/overview";

export function readOverview(): Promise<Overview> {
  return apiClient.get<Overview>(ROOT);
}

export function openOverview(): Promise<Overview> {
  return apiClient.post<Overview>(`${ROOT}/open`, {});
}

export function chooseOverviewAgent(agentId: string): Promise<Overview> {
  return apiClient.put<Overview>(`${ROOT}/agent`, { agent_id: agentId });
}

export async function moveOverviewChat(
  conversationId: string,
  groupId: string | null,
): Promise<void> {
  await apiClient.put(`${ROOT}/chats/${conversationId}/group`, { group_id: groupId });
}
