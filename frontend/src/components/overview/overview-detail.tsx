"use client";

import Link from "next/link";
import { ArrowLeft, ExternalLink } from "lucide-react";
import { useTranslations } from "next-intl";
import { useEffect, useRef } from "react";

import { Button } from "@/components/ui/button";
import { NativeSelect } from "@/components/ui/native-select";
import { ROUTES } from "@/lib/constants";
import type { OverviewGroup, OverviewItem } from "@/lib/overview-api";

import { OverviewChat } from "./overview-chat";
import { OPENED } from "./chat-guards";
import { OverviewStatusBadge } from "./overview-status";

/** One chat or task from the list, whole: its approvals and questions are answered here. */
export function OverviewDetail({
  scope,
  conversationId,
  item,
  groups,
  onMove,
  onOpen,
  onBack,
}: {
  scope: string;
  conversationId: string;
  /** Null for a chat a message linked to that is no longer in the list. */
  item: OverviewItem | null;
  groups: OverviewGroup[];
  onMove: (groupId: string | null) => void;
  /** Another chat to show in this one's place: a copy made of it, or the one it came from. */
  onOpen: (conversationId: string) => void;
  onBack: () => void;
}) {
  const t = useTranslations("overview");
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus({ preventScroll: true }), [conversationId]);
  return (
    <>
      <div className="border-border shrink-0 space-y-2 border-b px-4 pt-3 pb-3">
        <div className="-ms-2 flex items-center justify-between gap-2">
          <Button variant="ghost" size="sm" data-phone-back onClick={onBack}>
            <ArrowLeft className="size-4 rtl:rotate-180" aria-hidden />
            {t("back")}
          </Button>
          <Button asChild variant="ghost" size="sm">
            <Link href={`${ROUTES.CHAT}?id=${encodeURIComponent(conversationId)}`}>
              <ExternalLink className="size-4" aria-hidden />
              {t("openInChat")}
            </Link>
          </Button>
        </div>
        <h2
          ref={heading}
          tabIndex={-1}
          className="text-base font-semibold break-words outline-none"
        >
          {item ? item.title || t("untitled") : t("chat")}
        </h2>
        {item && (
          <div className="flex flex-wrap items-center gap-2">
            <OverviewStatusBadge item={item} />
            {groups.length > 0 && (
              <NativeSelect
                aria-label={t("group")}
                value={item.group_id ?? ""}
                onChange={(event) => onMove(event.target.value || null)}
                className="h-8 w-auto max-w-full py-0"
              >
                <option value="">{t("ungrouped")}</option>
                {groups.map((group) => (
                  <option key={group.id} value={group.id}>
                    {group.name}
                  </option>
                ))}
              </NativeSelect>
            )}
          </div>
        )}
      </div>
      <div className="relative min-h-0 flex-1">
        <OverviewChat
          scope={scope}
          conversationId={conversationId}
          guardId={OPENED}
          onOpen={onOpen}
        />
      </div>
    </>
  );
}
