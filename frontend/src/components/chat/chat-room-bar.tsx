"use client";

import { useState } from "react";
import { Share2 } from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui";
import { PeopleFaces } from "@/components/people/people-faces";
import { cn } from "@/lib/utils";
import type { ChatPerson, Conversation } from "@/types";
import { ShareDialog } from "./share-dialog";
import { RoomParticipantsButton } from "./room-participants-button";

interface ChatRoomBarProps {
  conversationId: string;
  conversation?: Conversation | null;
  /** Who has the conversation open, the reader included. */
  present: ChatPerson[];
  /** The reader's own id, so they are listed last and as "you". */
  meId: string | undefined;
  /** Whether the reader may share the conversation - its owner may. */
  canShare: boolean;
  className?: string;
}

/**
 * Who else is in this conversation right now, and who can join it.
 *
 * Each face carries the person's presence, so somebody here in focus shows it
 * the way they do everywhere else, and opens their card. The participant
 * control stays available even when nobody else is currently connected, and
 * sharing access remains separate from joining as a room participant.
 */
export function ChatRoomBar({
  conversationId,
  conversation,
  present,
  meId,
  canShare,
  className,
}: ChatRoomBarProps) {
  const t = useTranslations("chat.room");
  const tChat = useTranslations("chat");
  const [sharing, setSharing] = useState(false);
  const others = present.filter((person) => person.user_id !== meId);

  const names = others.map((person) => person.name);

  return (
    <div
      className={cn(
        "bg-background/85 border-border/60 flex items-center gap-3 rounded-xl border px-3 py-1.5 backdrop-blur",
        className,
      )}
    >
      {others.length > 0 && (
        <>
          <PeopleFaces people={others} />
          <span
            className="text-muted-foreground min-w-0 flex-1 truncate text-xs"
            title={names.join(", ")}
          >
            {/* `name` is read only for one other person, when the list is their name. */}
            {t("here", { count: others.length, name: names.join(", ") })}
          </span>
        </>
      )}
      <RoomParticipantsButton conversationId={conversationId} conversation={conversation ?? null} />
      {canShare && (
        <>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 shrink-0 gap-1.5 px-2 text-xs"
            aria-label={tChat("share")}
            title={tChat("share")}
            onClick={() => setSharing(true)}
          >
            <Share2 className="h-3.5 w-3.5" aria-hidden />
            <span className="sr-only sm:not-sr-only">{tChat("share")}</span>
          </Button>
          <ShareDialog
            key={conversationId}
            conversationId={conversationId}
            open={sharing}
            onOpenChange={setSharing}
          />
        </>
      )}
    </div>
  );
}
