"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { ChatContainer, ConversationSidebar } from "@/components/chat";
import { ChatLayout } from "@/components/chat/chat-layout";
import { PhoneChatBar, PhoneChatBarProvider } from "@/components/chat/phone-chat-bar";
import { useMcpOAuthOutcome } from "@/hooks";
import { useChatPrompt } from "@/hooks/use-chat-prompt";
import { useSuggestions } from "@/hooks/use-suggestions";
import { suggestionChatPrompt } from "@/lib/suggestion-chat-prompt";
import { useChatWith } from "@/hooks/use-chat-with";
import { useLinkedMessage } from "@/hooks/use-linked-message";
import { useModelPickerPrefetch } from "@/hooks/use-model-picker-prefetch";
import { useMounted } from "@/hooks/use-mounted";
import { usePhoneLayout } from "@/hooks/use-phone-layout";
import { useSidebarStore } from "@/stores/sidebar-store";
import { SAFE_AREA_CLEARANCE } from "@/lib/page-clearance";
import { StartExample } from "@/components/onboarding/start-example";
import { startGoal } from "@/lib/onboarding-api";
import { cn, setUrlParam } from "@/lib/utils";
import { usePathname, useRouter } from "@/lib/locale-navigation";
import { useConversationStore } from "@/stores";
import { useAgenticOSAskStore } from "@/stores/agenticos-ask-store";

function WarmModelPicker() {
  useModelPickerPrefetch();
  return null;
}

export default function ChatPage() {
  const mounted = useMounted();
  const phone = usePhoneLayout();
  const developer = useSidebarStore((state) => state.drawerMode === "developer");
  const params = useSearchParams();
  const t = useTranslations("inbox.chatDraft");
  const discuss = params.get("discuss");
  const validDiscuss = !!discuss && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(discuss);
  const suggested = useSuggestions(validDiscuss);
  const item =
    validDiscuss && !suggested.isLoading && !suggested.error
      ? suggested.suggestions.find((suggestion) => suggestion.id === discuss)
      : undefined;
  // An ask from elsewhere in the console - "Make an agent of this" - waits in the
  // store until written into the message box of the new AgenticOS chat it opened.
  const asked = useAgenticOSAskStore((state) => state.request);
  const answered = useAgenticOSAskStore((state) => state.answered);
  const composerDraft = item
    ? { text: suggestionChatPrompt(item, t), consume: () => setUrlParam("discuss", null) }
    : asked?.text
      ? { text: asked.text, consume: () => answered(asked.id) }
      : undefined;
  const example = startGoal(params.get("example"));
  const requestedConversationId = params.get("id");
  const [questionConversationId, questionRunId] = params.get("question")?.split(":") ?? [];
  const requestedThreadRootId = params.get("thread");
  const requestedMessageId = params.get("message");
  const [messageJumpRevision, setMessageJumpRevision] = useState(0);
  const router = useRouter();
  const pathname = usePathname();
  const trigger = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (requestedThreadRootId !== null) return;
    trigger.current?.focus();
    trigger.current = null;
  }, [requestedThreadRootId]);
  const changeThread = (root: string | null) => {
    const next = new URLSearchParams(params.toString());
    next.delete("message");
    const id = useConversationStore.getState().currentConversationId;
    if (id !== null) next.set("id", id);
    if (root === null) next.delete("thread");
    else next.set("thread", root);
    router.push(`${pathname}?${next}`, { scroll: false });
  };
  const openMessage = (target: {
    conversationId: string;
    messageId: string | null;
    threadRootMessageId?: string | null;
  }) => {
    // The linked message takes focus; closing an old thread must not reclaim it.
    trigger.current = null;
    const next = new URLSearchParams(params.toString());
    next.set("id", target.conversationId);
    if (target.messageId === null) next.delete("message");
    else next.set("message", target.messageId);
    if (target.threadRootMessageId) next.set("thread", target.threadRootMessageId);
    else next.delete("thread");
    setMessageJumpRevision((value) => value + 1);
    router.push(`${pathname}?${next}`, { scroll: false });
  };
  // A consent started from the chat comes back here, and the outcome is in the
  // query string exactly as it is on the servers page.
  useMcpOAuthOutcome();
  // Projects, desktop New Chat, and pinned-agent links start a fresh conversation.
  useChatWith();
  // A `?prompt=` address — the workflows list's "Describe a workflow" — seeds
  // the composer as a draft, never sent on the reader's behalf.
  const promptDraft = useChatPrompt();
  // A mention's notice opens the chat at the message that named the reader.
  useLinkedMessage(params.get("message"));
  // The ?id= query param is read by useConversations.fetchConversations on mount;
  // it sets currentConversationId AND loads messages atomically. Pre-setting the
  // id here would short-circuit that loader and leave the chat empty on refresh.
  return (
    <PhoneChatBarProvider>
      {/* Keep the conversation mounted when the drawer changes mode. A phone
          in Chat can wait for the user to open the provider/key library. */}
      {mounted && (!phone || developer) && <WarmModelPicker />}
      <div className={cn("flex min-h-0 min-w-0 flex-1 overflow-hidden", SAFE_AREA_CLEARANCE)}>
        <ConversationSidebar onSelectSearchResult={openMessage} />
        {/* Room at the top of the transcript for
          the buttons floating over it on a phone. */}
        <div className="relative min-h-0 min-w-0 flex-1 max-lg:[&_[data-chat-model-header]~[data-chat-scroller]_[data-transcript]]:pt-4 max-lg:[&_[data-chat-scroller]]:scroll-pt-20 max-lg:[&_[data-transcript]]:pt-20">
          {phone && <PhoneChatBar openingThread={!!requestedConversationId} />}
          <ChatLayout>
            <ChatContainer
              redirectRooms
              composerDraft={composerDraft ?? promptDraft}
              requestedQuestionRunId={
                questionConversationId === requestedConversationId ? questionRunId : null
              }
              requestedConversationId={requestedConversationId}
              requestedThreadRootId={requestedThreadRootId}
              requestedMessageId={requestedMessageId}
              messageJumpRevision={messageJumpRevision}
              onOpenParent={openMessage}
              onOpenMessage={openMessage}
              onOpenThread={(root) => {
                const opener = document.activeElement;
                // A notice inside a thread disappears when its root changes. Keep
                // the main-room opener so closing the final panel can restore focus.
                if (
                  opener instanceof HTMLElement &&
                  opener.closest('[data-tour="chat-room-thread-panel"]') === null
                )
                  trigger.current = opener;
                changeThread(root);
              }}
              onCloseThread={() => {
                changeThread(null);
              }}
              emptyState={
                example
                  ? (onPick) => <StartExample key={example} goal={example} onRun={onPick} />
                  : undefined
              }
            />
          </ChatLayout>
        </div>
      </div>
    </PhoneChatBarProvider>
  );
}
