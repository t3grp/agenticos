import type { ConversationMessage } from "./conversation";
import type { MessageReply } from "./chat";
import type { RawMessage } from "@/lib/conversation-to-chat";
import type { FileUploadResponse } from "@/lib/file-api";
import type { RoomThreadContextRead } from "./room-thread-context";

export type RoomRequestStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "awaiting_answer"
  | "completed"
  | "failed"
  | "cancelled"
  | "interrupted";

export interface RoomAgentRequest {
  id: string;
  message_id: string;
  conversation_id: string;
  requester_id: string;
  agent_id: string;
  status: RoomRequestStatus;
  run_id: string | null;
  error: string | null;
  created_at: string;
  /** How this request was selected. */
  dispatch: "explicit" | "mention" | "automatic";
  thread_root_message_id?: string | null;
}

export interface RoomParticipantRef {
  kind: "user" | "agent";
  id: string;
}

export interface RoomParticipantRead extends RoomParticipantRef {
  name: string;
  avatar_url: string | null;
  is_member: boolean;
  can_add: boolean;
  can_mention: boolean;
  /** Only meaningful for agent participants. */
  auto_reply: boolean;
}

export interface RoomParticipantsRead {
  conversation_id: string;
  /** Null for an older project room, whose access is governed by project ACL. */
  visibility: "private" | "public" | null;
  can_post: boolean;
  can_manage: boolean;
  items: RoomParticipantRead[];
}

export interface RoomMentionablesRead {
  items: RoomParticipantRead[];
}

export interface CreateRoomConversationInput {
  title: string;
  visibility: "private" | "public";
  participants: RoomParticipantRef[];
}

export interface RoomRequestList {
  items: RoomAgentRequest[];
  total: number;
  /** The current project's use grant, independent of who created the chat. */
  can_post: boolean;
}

export interface RoomMessageCreate {
  client_message_id: string;
  content: string;
  reply_to_message_id?: string | null;
  reply_to_excerpt?: string | null;
  thread_root_message_id?: string | null;
  /** Legacy single-agent responder selection; retained for older clients. */
  agent_id?: string | null;
  /** Explicit room recipients. These are separate from single-agent resource mentions. */
  mentions?: RoomParticipantRef[];
  /** Uploaded files are linked atomically with this message before any agent runs. */
  file_ids?: string[];
  intent?: "message" | "ask_lead";
  expected_policy_revision?: number;
}

export interface RoomMessageResult {
  message: ConversationMessage;
  requests?: RoomAgentRequest[];
  /** Legacy first-request field. */
  request: RoomAgentRequest | null;
}

export interface RoomThreadPage {
  root: RawMessage;
  items: RawMessage[];
  total: number;
  can_post: boolean;
  state?: "open" | "closed" | "archived";
  can_manage?: boolean;
  following?: boolean;
  unread?: number;
  /** Included snapshot context, separate from the root and actual replies. */
  context?: RoomThreadContextRead | null;
  context_messages?: RawMessage[];
}

/** A browser draft and its frozen, possibly committed submission. Never persisted. */
export interface RoomDraft {
  content: string;
  roomMentions: RoomDraftMention[];
  attachments: FileUploadResponse[];
  pendingUploads: RoomPendingUpload[];
  uploadError: string | null;
  intent: "message" | "ask_lead";
  reply: MessageReply | null;
  attempt: { input: RoomMessageCreate; reply: MessageReply | null } | null;
  sending: boolean;
  error: string | null;
}

export interface RoomPendingUpload {
  id: string;
  name: string;
  size: number;
}

/** The exact visible token tied to one participant identity in a room draft. */
export interface RoomDraftMention extends RoomParticipantRef {
  name: string;
  start: number;
  end: number;
}

import type { ChatPerson } from "@/types/conversation";

/** Who finds a room: everybody in the organization, or only the people put in it. */
export type RoomVisibility = "open" | "private";

/** What a member may do in a room: its owners manage it, everybody in it reads it. */
export type RoomRole = "owner" | "member";

/**
 * A conversation people share by membership (#3902).
 *
 * Listed to its members and, while it is open and not archived, to anybody in
 * the organization who may join it. What it says is for its members only.
 */
export interface Room {
  id: string;
  name: string;
  description: string | null;
  visibility: RoomVisibility;
  is_archived: boolean;
  member_count: number;
  /** The reader's role in the room; null when they are not in it. */
  my_role: RoomRole | null;
  /** The room everybody in the organization is in; nobody leaves, closes or archives it. */
  is_global?: boolean;
  /** Messages since the reader last opened it, their own left out; 0 outside it. */
  unread_count: number;
  /** Whether one of those unread messages names the reader. */
  mentioned: boolean;
  /** Whether the reader's phone and browser stay quiet about it; one naming them is told anyway. */
  muted?: boolean;
  /** The other person, where this is a conversation between two; null for a room. */
  direct: ChatPerson | null;
  /** When the reader last opened it; null before the first time. */
  last_read_at: string | null;
  /** How many people talk in the room's voice call now; 0 without one. */
  call_count: number;
  created_at: string;
  updated_at: string | null;
}

export interface RoomList {
  items: Room[];
  total: number;
}

export interface RoomMember {
  person: ChatPerson;
  role: RoomRole;
  joined_at: string;
}

export interface RoomMemberList {
  items: RoomMember[];
  total: number;
}

export interface RoomCreate {
  name: string;
  description?: string | null;
  visibility: RoomVisibility;
  member_ids: string[];
}

/** Only the fields sent change; `is_archived` alone an administrator may change too. */
export interface RoomUpdate {
  name?: string;
  description?: string | null;
  visibility?: RoomVisibility;
  is_archived?: boolean;
}
