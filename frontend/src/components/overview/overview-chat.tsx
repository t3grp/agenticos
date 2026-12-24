"use client";

import { useEffect, useRef } from "react";

import { ChatContainer } from "@/components/chat/chat-container";
import { useConversations } from "@/hooks/use-conversations";
import { useConversationStore } from "@/stores";
import { ChatScope } from "@/stores/chat-scope";

/**
 * One saved conversation with stores of its own, so the ongoing chat and the task
 * open beside it neither share a draft nor take over the main chat's thread.
 */
export function OverviewChat({
  scope,
  conversationId,
  agentId = null,
}: {
  /** The person and organization: a chat never outlives a switch of either. */
  scope: string;
  conversationId: string;
  /** The one agent this chat is with; null keeps the picker, as in any other chat. */
  agentId?: string | null;
}) {
  return (
    <ChatScope key={`${scope}:${conversationId}:${agentId ?? ""}`} agentId={agentId}>
      <ScopedChat conversationId={conversationId} agentFixed={agentId !== null} />
    </ChatScope>
  );
}

function ScopedChat({
  conversationId,
  agentFixed,
}: {
  conversationId: string;
  agentFixed: boolean;
}) {
  const { selectConversation } = useConversations();
  const current = useConversationStore((state) => state.currentConversationId);
  const requested = useRef(false);
  useEffect(() => {
    if (current === conversationId || requested.current) return;
    requested.current = true;
    void selectConversation(conversationId);
  }, [current, conversationId, selectConversation]);
  return <ChatContainer requestedConversationId={conversationId} agentFixed={agentFixed} />;
}
