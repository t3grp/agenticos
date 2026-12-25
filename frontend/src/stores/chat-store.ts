"use client";

import { canonicalParts, mergeToolCall } from "@/lib/turn-timeline";

import { retainQuestionAnswerResult } from "@/lib/question-answers";
import { toolLookupName } from "@/lib/tool-identity";
import { retainNextSteps } from "@/lib/next-step-events";

import { create, createStore, type StateCreator } from "zustand";

import { scopedStore } from "./chat-scope-context";
import type { TranscriptIdentity } from "./conversation-store";
import { clientId } from "@/lib/ids";
import type { ChatMessage, MessagePart, MessageReply, ToolCall } from "@/types";
import type { RoomDraft } from "@/types/room";
import type { RoomDecisionAttempt } from "@/types/room-routing";

export const EMPTY_ROOM_DRAFT: RoomDraft = {
  content: "",
  roomMentions: [],
  attachments: [],
  pendingUploads: [],
  uploadError: null,
  intent: "message",
  reply: null,
  attempt: null,
  sending: false,
  error: null,
};

/** A tab's correlation id is meaningful only for its author in this conversation. */
function promptKey(message: ChatMessage): string | undefined {
  if (
    message.role !== "user" ||
    !message.clientMessageId ||
    !message.sender ||
    !message.conversationId
  )
    return undefined;
  return JSON.stringify([message.conversationId, message.sender.user_id, message.clientMessageId]);
}

function persistedAliases(local: ChatMessage[], history: ChatMessage[]): Map<string, string> {
  const aliases = new Map<string, string>();
  const prompts = new Map<string, number | null>();
  history.forEach((message, index) => {
    const key = promptKey(message);
    if (key !== undefined) prompts.set(key, prompts.has(key) ? null : index);
  });
  local.forEach((message, index) => {
    if (message.role !== "user") return;
    const key = promptKey(message);
    const stableIndex = history.findIndex((saved) => saved.id === message.id);
    const savedIndex =
      stableIndex >= 0 ? stableIndex : key === undefined ? undefined : prompts.get(key);
    if (typeof savedIndex !== "number") return;
    const saved = history[savedIndex]!;
    aliases.set(message.id, saved.id);
    // Only this prompt's initial local answer, never a later turn or a resumed
    // segment whose saved history contains several distinct assistant messages.
    const answer = local[index + 1];
    if (answer?.role !== "assistant" || !answer.isTemporaryId) return;
    const suffix = history.slice(savedIndex + 1);
    const boundary = suffix.findIndex((item) => item.role === "user");
    // The saved prompt carries its run too, and the run is what an answer belongs
    // to: another turn's answer saved after this prompt - one asked earlier and
    // still being written - is not this one's, however close it sits.
    const run = answer.runId ?? saved.runId;
    const responses = run
      ? history.filter((item) => item.role === "assistant" && item.runId === run)
      : (boundary < 0 ? suffix : suffix.slice(0, boundary)).filter(
          (item) => item.role === "assistant",
        );
    if (responses.length === 1) {
      aliases.set(answer.id, responses[0]!.id);
    }
  });
  // HTTP continuations have no message_saved frame. Their text and call ids
  // arrive again in persisted rows, sometimes split across several segments.
  for (const message of local) {
    if (!message.isLocalContinuation || !message.runId) continue;
    const run = history.filter(
      (saved) =>
        saved.role === "assistant" && saved.runId === message.runId && !saved.isLocalContinuation,
    );
    const calls = message.toolCalls ?? [];
    const savedCalls = new Set(
      run.flatMap((saved) => (saved.toolCalls ?? []).map((call) => call.id)),
    );
    if (!calls.every((call) => savedCalls.has(call.id))) continue;
    const match = message.content
      ? run.find((saved) => saved.content === message.content)
      : calls.length > 0
        ? run.find((saved) => saved.toolCalls?.some((call) => call.id === calls.at(-1)?.id))
        : undefined;
    if (match) aliases.set(message.id, match.id);
  }
  return aliases;
}

/** Keep recovery without a save acknowledgement limited to plain text.
 * Rich outcomes and paused controls may still address the local message ID. */
function plainTextAnswer(message: ChatMessage): boolean {
  if (
    message.isLocalContinuation ||
    message.runWaitingFor ||
    message.runFailed ||
    message.runError ||
    message.wasStopped ||
    message.interrupted ||
    message.thinking ||
    message.toolCalls?.length ||
    message.files?.length ||
    message.fileIds?.length ||
    message.mentions?.length ||
    message.roomMentions?.length ||
    message.replyTo
  )
    return false;
  const parts = message.parts ?? [];
  return (
    parts.length === 0 ||
    (parts.length === 1 && parts[0]!.type === "text" && parts[0]!.content === message.content)
  );
}

/** Replayed partial receipts retain choices by invocation id, never by question wording. */
function retainToolOutcomes(saved: ChatMessage, previous: ChatMessage): ChatMessage {
  const known = new Map((previous.toolCalls ?? []).map((call) => [call.id, call]));
  const retain = (call: ToolCall): ToolCall => {
    const before = known.get(call.id);
    if (!before || before.name !== call.name) return call;
    // A partial transcript must not undo an observed result. Keep only the
    // status here: output omitted from history may no longer be visible.
    const status =
      call.status === "unfinished" && (before.status === "completed" || before.status === "error")
        ? before.status
        : call.status;
    if (toolLookupName(call) === "ask_user_question")
      return {
        ...call,
        status,
        result: retainQuestionAnswerResult(call.args, before.result, call.result),
      };
    return status === call.status ? call : { ...call, status };
  };
  return {
    ...saved,
    toolCalls: saved.toolCalls?.map(retain),
    parts: saved.parts?.map((part) =>
      part.toolCall ? { ...part, toolCall: retain(part.toolCall) } : part,
    ),
  };
}

/** Where a streaming message stood when a model request began, for `rewindMessage`. */
export interface MessageMark {
  parts: number;
  /** The trailing part's text length, or `null` when it holds none. */
  lastPart: number | null;
  content: number;
  thinking: number | null;
  toolCalls: number;
}

export function messageMark(message: ChatMessage): MessageMark {
  const parts = message.parts ?? [];
  const last = parts[parts.length - 1];
  return {
    parts: parts.length,
    lastPart: last?.content === undefined ? null : last.content.length,
    content: message.content.length,
    thinking: message.thinking === undefined ? null : message.thinking.length,
    toolCalls: message.toolCalls?.length ?? 0,
  };
}

export interface ChatState {
  messages: ChatMessage[];
  /** Set atomically with the converted transcript, before its socket may attach. */
  loadedTranscript: TranscriptIdentity | null;
  isStreaming: boolean;

  addMessage: (message: ChatMessage) => void;
  updateMessage: (id: string, updater: (msg: ChatMessage) => ChatMessage) => void;
  /** Take a message back off the transcript: one the server refused before saving it. */
  removeMessage: (id: string) => void;
  updateMessagesWhere: (
    predicate: (msg: ChatMessage) => boolean,
    updater: (msg: ChatMessage) => ChatMessage,
  ) => void;
  addToolCall: (messageId: string, toolCall: ToolCall) => void;
  updateToolCall: (messageId: string, toolCallId: string, update: Partial<ToolCall>) => void;
  /** Append a streamed text delta - extends the trailing text part or
   *  starts a new one, keeping the flat `content` aggregate in sync. `fresh`
   *  starts one regardless: the delta opens a new model response. */
  appendTextDelta: (messageId: string, text: string, fresh?: boolean) => void;
  /** Append a streamed reasoning delta - same logic for "thinking" parts. */
  appendThinkingDelta: (messageId: string, text: string) => void;
  /** Add a tool call as an ordered part (and to the flat `toolCalls`). */
  addToolCallPart: (messageId: string, toolCall: ToolCall) => void;
  /** Update a tool call inside its part and the flat `toolCalls`. */
  updateToolCallPart: (messageId: string, toolCallId: string, update: Partial<ToolCall>) => void;
  /** Take back what a replaced model response streamed since `mark`. */
  rewindMessage: (messageId: string, mark: MessageMark) => void;
  setStreaming: (streaming: boolean) => void;
  clearMessages: () => void;
  /** Reconcile stored rows while retaining later turns and unsaved local outcomes. */
  rereadMessages: (history?: ChatMessage[], identity?: TranscriptIdentity | null) => void;
  /** The message the next turn replies to, chosen with Reply; null for none. */
  replyTo: MessageReply | null;
  setReplyTo: (reply: MessageReply | null) => void;
  roomDrafts: Record<string, RoomDraft>;
  roomDecisionAttempts: Record<string, RoomDecisionAttempt>;
  setRoomDecisionAttempt: (key: string, attempt: RoomDecisionAttempt | null) => void;
  roomDraftGeneration: number;
  updateRoomDraft: (key: string, update: (draft: RoomDraft) => RoomDraft) => void;
  clearRoomDrafts: () => void;
  rereadRoomThread: (history: ChatMessage[], root: string, identity: TranscriptIdentity) => void;
}

function reconcileTranscript(
  state: Pick<ChatState, "messages" | "loadedTranscript">,
  history: ChatMessage[],
  identity: TranscriptIdentity | null,
) {
  const previous = state.loadedTranscript;
  const sameTranscript =
    identity !== null &&
    previous !== null &&
    previous.conversationId === identity.conversationId &&
    previous.selectionVersion === identity.selectionVersion &&
    previous.accountId === identity.accountId &&
    (previous.tenantId === identity.tenantId ||
      // Only a successful history commit may give an unresolved live
      // transcript its concrete tenant. The stored identity changes now;
      // null never acts as a wildcard for a later tenant or socket attach.
      (previous.tenantId === null && identity.tenantId !== null));
  const local = identity !== null && !sameTranscript ? [] : state.messages;
  // An empty refresh can have started before a live message arrived. Keep
  // those newer messages only within this exact loaded selection/session.
  if (history.length === 0)
    return { messages: identity === null ? [] : local, loadedTranscript: identity };
  const incoming = new Map(history.map((message) => [message.id, message]));
  const aliases = persistedAliases(local, history);
  const savedId = (message: ChatMessage): string =>
    aliases.get(message.id) ?? message.persistedId ?? message.id;
  const anchor = local.findLastIndex((message) => incoming.has(savedId(message)));
  // More came than one page holds, so nothing here is in it: what the server has of
  // the old rows is paged back to, and drawn after the new ones would be out of place.
  const oldest = history[0]!.timestamp.getTime();
  const pagedOut = (message: ChatMessage) =>
    anchor === -1 && !message.isTemporaryId && message.timestamp.getTime() < oldest;
  // Runs with a saved answer this client has not drawn yet. A dropped bubble
  // of one has landed under those rows - including a continuation streamed
  // after a question card, which has no prompt beside it to be matched through.
  const drawn = new Set(local.map(savedId));
  const landedRuns = new Set(
    history
      .filter((message) => message.role === "assistant" && message.runId && !drawn.has(message.id))
      .map((message) => message.runId),
  );
  // The run of the question each dropped bubble answers: its own when it has
  // one, the saved question's before it otherwise - wherever another turn's
  // answer has landed between them since.
  const failedRuns = new Map(
    history.filter((m) => m.role === "user" && m.runFailed && m.runId).map((m) => [m.runId, m]),
  );
  const droppedRuns = new Map<string, string | undefined>();
  let questionRun: string | undefined;
  for (const message of local) {
    if (message.role === "user")
      questionRun = incoming.get(savedId(message))?.runId ?? message.runId;
    else if (message.socketDropped) droppedRuns.set(message.id, message.runId ?? questionRun);
  }
  const before = new Map<string | undefined, ChatMessage[]>();
  let nextPersisted: string | undefined;
  // The server's ordinal order is authoritative, including tied timestamps.
  // Local-only outcomes keep their place beside the nearest persisted row.
  for (let index = local.length - 1; index >= 0; index--) {
    const message = local[index]!;
    const id = savedId(message);
    const persisted = incoming.get(id);
    if (persisted) {
      nextPersisted = id;
      const previous = local[index - 1];
      // An exact plain-text snapshot can recover a missed save acknowledgement.
      // Rich and parked outcomes retain their local details and control pointers.
      const awaitingSave =
        message.role === "assistant" &&
        !message.socketDropped &&
        message.isTemporaryId &&
        aliases.has(message.id) &&
        previous?.role === "user" &&
        !previous.isTemporaryId &&
        incoming.has(previous.id) &&
        (message.content !== persisted.content ||
          message.usage !== undefined ||
          !plainTextAnswer(message) ||
          !plainTextAnswer(persisted));
      incoming.set(
        id,
        message.isStreaming || awaitingSave
          ? { ...message, persistedId: id }
          : {
              ...retainNextSteps(
                retainToolOutcomes(
                  persisted.isPinned === undefined && message.isPinned !== undefined
                    ? { ...persisted, isPinned: message.isPinned }
                    : persisted,
                  message,
                ),
                message,
              ),
              renderKey: message.renderKey ?? message.id,
            },
      );
    } else if (
      message.socketDropped &&
      message.isTemporaryId &&
      landedRuns.has(droppedRuns.get(message.id))
    ) {
      // Replaced by its run's saved rows, which the transcript draws.
    } else if (
      message.threadRootMessageId !== undefined ||
      message.isStreaming ||
      (message.role === "assistant" && message.isTemporaryId) ||
      (index > anchor && !pagedOut(message))
    ) {
      const group = before.get(nextPersisted) ?? [];
      // A worker can die before saving a reply. Keep the local partial
      // bubble and surface the outcome of that exact run below it.
      const failure = message.socketDropped
        ? failedRuns.get(droppedRuns.get(message.id))
        : undefined;
      group.push(
        failure
          ? {
              ...message,
              runId: failure.runId,
              runFailed: true,
              runError: failure.runError,
              isStreaming: false,
            }
          : message,
      );
      before.set(nextPersisted, group);
    }
  }
  const messages = [...incoming.entries()].flatMap(([id, message]) => [
    ...(before.get(id) ?? []).reverse(),
    message,
  ]);
  messages.push(...(before.get(undefined) ?? []).reverse());
  return { messages, loadedTranscript: identity };
}

const chatState: StateCreator<ChatState> = (set) => ({
  messages: [],
  loadedTranscript: null,
  isStreaming: false,
  replyTo: null,
  roomDrafts: {},
  roomDecisionAttempts: {},
  roomDraftGeneration: 0,

  addMessage: (message) =>
    set((state) => {
      // A persisted update can beat the HTTP response that describes it.
      if (
        message.isLocalContinuation &&
        persistedAliases([message], state.messages).has(message.id)
      )
        return state;
      return { messages: [...state.messages, message] };
    }),

  updateMessage: (id, updater) =>
    set((state) => {
      const index = state.messages.findIndex(
        (message) => message.id === id || message.persistedId === id,
      );
      if (index < 0) return state;
      const updated = updater(state.messages[index]!);
      // History may arrive before message_saved renames the live bubble. Keep
      // its render key and current content, replacing the already-fetched row.
      return {
        messages: state.messages.flatMap((message, position) =>
          position === index ? [updated] : message.id === updated.id ? [] : [message],
        ),
      };
    }),

  removeMessage: (id) =>
    set((state) => ({
      messages: state.messages.filter((msg) => msg.id !== id),
    })),

  updateMessagesWhere: (predicate, updater) =>
    set((state) => ({
      messages: state.messages.map((msg) => (predicate(msg) ? updater(msg) : msg)),
    })),

  addToolCall: (messageId, toolCall) =>
    set((state) => ({
      messages: state.messages.map((msg) =>
        msg.id === messageId ? { ...msg, toolCalls: [...(msg.toolCalls || []), toolCall] } : msg,
      ),
    })),

  updateToolCall: (messageId, toolCallId, update) =>
    set((state) => ({
      messages: state.messages.map((msg) =>
        msg.id === messageId
          ? {
              ...msg,
              toolCalls: msg.toolCalls?.map((tc) =>
                tc.id === toolCallId ? mergeToolCall(tc, update) : tc,
              ),
            }
          : msg,
      ),
    })),

  appendTextDelta: (messageId, text, fresh = false) =>
    set((state) => ({
      messages: state.messages.map((msg) => {
        if (msg.id !== messageId) return msg;
        const parts: MessagePart[] = msg.parts ? [...msg.parts] : [];
        const last = parts[parts.length - 1];
        if (last && last.type === "text" && !fresh) {
          parts[parts.length - 1] = { ...last, content: (last.content ?? "") + text };
        } else {
          parts.push({ id: clientId(), type: "text", content: text });
        }
        return { ...msg, parts, content: msg.content + text };
      }),
    })),

  appendThinkingDelta: (messageId, text) =>
    set((state) => ({
      messages: state.messages.map((msg) => {
        if (msg.id !== messageId) return msg;
        const parts: MessagePart[] = msg.parts ? [...msg.parts] : [];
        const last = parts[parts.length - 1];
        if (last && last.type === "thinking") {
          parts[parts.length - 1] = { ...last, content: (last.content ?? "") + text };
        } else {
          parts.push({ id: clientId(), type: "thinking", content: text });
        }
        return { ...msg, parts, thinking: (msg.thinking ?? "") + text };
      }),
    })),

  addToolCallPart: (messageId, toolCall) =>
    set((state) => ({
      messages: state.messages.map((msg) =>
        msg.id === messageId
          ? {
              ...msg,
              parts: canonicalParts([
                ...(msg.parts ?? []),
                { id: clientId(), type: "tool", toolCall },
              ]),
              toolCalls: msg.toolCalls?.some((call) => call.id === toolCall.id)
                ? msg.toolCalls.map((call) =>
                    call.id === toolCall.id ? mergeToolCall(call, toolCall) : call,
                  )
                : [...(msg.toolCalls ?? []), toolCall],
            }
          : msg,
      ),
    })),

  updateToolCallPart: (messageId, toolCallId, update) =>
    set((state) => ({
      messages: state.messages.map((msg) =>
        msg.id === messageId
          ? {
              ...msg,
              parts: msg.parts?.map((p) =>
                p.type === "tool" && p.toolCall && p.toolCall.id === toolCallId
                  ? { ...p, toolCall: mergeToolCall(p.toolCall, update) }
                  : p,
              ),
              toolCalls: msg.toolCalls?.map((tc) =>
                tc.id === toolCallId ? mergeToolCall(tc, update) : tc,
              ),
            }
          : msg,
      ),
    })),

  rewindMessage: (messageId, mark) =>
    set((state) => ({
      messages: state.messages.map((msg) => {
        if (msg.id !== messageId) return msg;
        const parts = (msg.parts ?? []).slice(0, mark.parts);
        const last = parts[parts.length - 1];
        if (last?.content !== undefined && mark.lastPart !== null)
          parts[parts.length - 1] = { ...last, content: last.content.slice(0, mark.lastPart) };
        // A correction reached the model whichever response stands.
        const steers = (msg.parts ?? []).slice(mark.parts).filter((part) => part.type === "steer");
        return {
          ...msg,
          parts: [...parts, ...steers],
          content: msg.content.slice(0, mark.content),
          thinking: mark.thinking === null ? undefined : msg.thinking?.slice(0, mark.thinking),
          toolCalls: msg.toolCalls?.slice(0, mark.toolCalls),
        };
      }),
    })),

  setStreaming: (streaming) => set({ isStreaming: streaming }),

  // Another conversation opened: a reply chosen in this one goes with it.
  clearMessages: () => set({ messages: [], replyTo: null, loadedTranscript: null }),
  rereadMessages: (history = [], identity = null) =>
    set((state) => reconcileTranscript(state, history, identity)),
  rereadRoomThread: (history, root, identity) =>
    set((state) => {
      const loaded = state.loadedTranscript;
      if (
        loaded === null ||
        loaded.conversationId !== identity.conversationId ||
        loaded.selectionVersion !== identity.selectionVersion ||
        loaded.accountId !== identity.accountId ||
        loaded.tenantId !== identity.tenantId ||
        history.some(
          (message) =>
            message.conversationId !== identity.conversationId ||
            message.threadRootMessageId !== root,
        )
      )
        return state;
      const selected = state.messages.filter((message) => message.threadRootMessageId === root);
      const result = reconcileTranscript(
        { messages: selected, loadedTranscript: loaded },
        history,
        identity,
      );
      return {
        messages: [
          ...state.messages.filter((message) => message.threadRootMessageId !== root),
          ...result.messages,
        ],
      };
    }),
  setReplyTo: (replyTo) => set({ replyTo }),
  updateRoomDraft: (key, update) =>
    set((state) => ({
      roomDrafts: { ...state.roomDrafts, [key]: update(state.roomDrafts[key] ?? EMPTY_ROOM_DRAFT) },
    })),
  setRoomDecisionAttempt: (key, attempt) =>
    set((state) => {
      const roomDecisionAttempts = { ...state.roomDecisionAttempts };
      if (attempt === null) delete roomDecisionAttempts[key];
      else roomDecisionAttempts[key] = attempt;
      return { roomDecisionAttempts };
    }),
  clearRoomDrafts: () =>
    set((state) => ({
      roomDrafts: {},
      roomDecisionAttempts: {},
      roomDraftGeneration: state.roomDraftGeneration + 1,
    })),
});

/** A copy of its own, for a conversation in a scope - see `ChatScope`. */
export const createChatStore = () => createStore<ChatState>()(chatState);

export const useChatStore = scopedStore(create<ChatState>()(chatState), (scope) => scope.chat);
