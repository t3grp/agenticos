"use client";

import { useTranslations } from "next-intl";
import { useEffect, useEffectEvent, useRef } from "react";

import { ChatContainer } from "@/components/chat/chat-container";
import { ErrorState } from "@/components/states";
import { useConversations } from "@/hooks/use-conversations";
import { useConversationStore } from "@/stores";
import { ChatScope } from "@/stores/chat-scope";

interface OverviewChatProps {
  conversationId: string;
  /** Names what is still queued here, so closing this chat can ask about it. */
  guardId: string;
  /** Another chat this one leads to: a copy just made of it, or the one it was copied from. */
  onOpen: (conversationId: string) => void;
}

/**
 * One saved conversation with stores of its own, so the ongoing chat and the task
 * open beside it neither share a draft nor take over the main chat's thread.
 */
export function OverviewChat({
  scope,
  agentId = null,
  ...chat
}: OverviewChatProps & {
  /** The person and organization: a chat never outlives a switch of either. */
  scope: string;
  /** The one agent this chat is with; null keeps the picker, as in any other chat. */
  agentId?: string | null;
}) {
  return (
    <ChatScope key={`${scope}:${chat.conversationId}:${agentId ?? ""}`} agentId={agentId}>
      <ScopedChat {...chat} agentFixed={agentId !== null} />
    </ChatScope>
  );
}

function ScopedChat({
  conversationId,
  guardId,
  onOpen,
  agentFixed,
}: OverviewChatProps & { agentFixed: boolean }) {
  const t = useTranslations("overview");
  const common = useTranslations("common");
  const { selectConversation } = useConversations();
  const current = useConversationStore((state) => state.currentConversationId);
  const failed = useConversationStore(
    (state) =>
      state.error !== null &&
      state.currentConversationId === conversationId &&
      state.currentMessages.length === 0,
  );
  const requested = useRef(false);
  const leadsTo = useEffectEvent(onOpen);
  useEffect(() => {
    if (current === conversationId) {
      requested.current = false;
      return;
    }
    // This place is one conversation's. A copy made in it opens where the page opens
    // chats, and this one goes back to the conversation it was given.
    if (current !== null) leadsTo(current);
    if (requested.current) return;
    requested.current = true;
    void selectConversation(conversationId);
  }, [current, conversationId, selectConversation]);
  if (failed)
    return (
      <ErrorState
        className="m-4"
        description={t("chatFailed")}
        cta={{
          label: common("retry"),
          onClick: () => void selectConversation(conversationId),
        }}
      />
    );
  return (
    <ChatContainer
      requestedConversationId={conversationId}
      agentFixed={agentFixed}
      guardId={guardId}
      onOpenParent={(source) => onOpen(source.conversationId)}
    />
  );
}
