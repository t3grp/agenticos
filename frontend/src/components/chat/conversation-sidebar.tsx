"use client";

import { createPortal } from "react-dom";
import { useResponsiveChatShell } from "@/components/layout/responsive-chat-shell";
import { usePhoneLayout } from "@/hooks/use-phone-layout";

import { ProjectAvatar } from "@/components/projects/project-avatar";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useSearchParams } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { useAgents, useConversations } from "@/hooks";
import { ConversationSearchDialog } from "@/components/chat/conversation-search-dialog";
import type { ConversationMessageSearchTarget } from "@/lib/conversation-message-search-api";
import { AgentPresenceRail, AgentPresenceSection } from "@/components/chat/agent-presence-section";
import { useListLayout } from "./chat-layout-settings";
import type { ChatListLayout } from "@/stores/chat-sidebar-store";
import {
  Button,
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Skeleton,
} from "@/components/ui";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetClose } from "@/components/ui";
import { IconButton } from "@/components/ui";
import { useConversationAgentLabel } from "@/hooks/use-conversation-agent-label";
import { ConversationAgents } from "@/components/agents/conversation-agents";
import { cn, setUrlParam, timeAgo } from "@/lib/utils";
import {
  useAgentSelectionStore,
  useAuthStore,
  useChatBandsStore,
  useChatListModeStore,
  useChatSidebarStore,
  useSidebarStore,
  useWorkingStore,
  type ChatListMode,
} from "@/stores";
import {
  DEFAULT_COLLAPSED_BANDS,
  LONG_LIST,
  useChatListPreferencesStore,
} from "@/stores/chat-sidebar-store";
import { useChatPanelStore } from "@/stores/chat-panel-store";
import { useSourcesPanelStore } from "@/stores/sources-panel-store";
import { useChanged } from "@/hooks/use-changed";
import { useProjects } from "@/hooks/use-projects";
import {
  useLeaveSharedConversation,
  useSharedConversations,
} from "@/hooks/use-conversation-shares";
import {
  RefreshCw,
  Archive,
  ArchiveRestore,
  Star,
  ChevronLeft,
  ChevronDown,
  ChevronRight,
  GitBranch,
  LogOut,
  Users,
  Loader2,
  MoreVertical,
  Pencil,
  Search,
  SearchX,
  Share2,
  SquareKanban,
  SquarePen,
  Trash2,
  DoorOpen,
} from "lucide-react";
import Link from "next/link";
import { ROUTES } from "@/lib/constants";
import { InboxIcon as Inbox, ChatIcon as MessageSquare } from "@/components/icons/product-icons";
import type { Conversation, ConversationAgent } from "@/types";
import {
  ConversationFilters,
  DEFAULT_SORT,
  isConversationSort,
  splitSort,
  type ConversationSort,
} from "./conversation-filters";
import { ShareDialog } from "./share-dialog";
import { WorkStatusIcon, WorkStatusSubmenu } from "./work-status";
import { IconTooltip } from "@/components/ui/tooltip";
import { BOARD_COLUMNS, mayChangeStatus, type BoardColumn } from "@/hooks/use-conversation-board";
import { useTurnElapsed } from "./work-fold";
import { formatElapsed } from "@/lib/elapsed";
import { ConversationProjectPicker } from "./conversation-project-picker";
import { RoomDirectoryDialog } from "./room-directory-dialog";
import { RoomParticipantsDialog } from "./room-participants-dialog";

type SidebarLayout = "compact" | "comfortable" | "workspace";
function sidebarLayout(value: string | null): SidebarLayout {
  return value === "compact" || value === "comfortable" || value === "workspace"
    ? value
    : "workspace";
}

interface ConversationItemProps {
  layout?: SidebarLayout;
  conversation: Conversation;
  isActive: boolean;
  onSelect: () => void;
  onDelete: () => void;
  onArchive: () => void;
  onUnarchive: () => void;
  onRename: (title: string) => void;
  onShare: () => void;
  onMoveProject: () => void;
  onFavourite: (favourite: boolean) => void;
  /** Somebody else's thread shared with the reader: theirs to rename, share, archive or delete. */
  shared?: boolean;
  /** Take a shared thread out of the reader's chats. */
  onLeave?: () => void;
}

/** How long a thread left mid-answer keeps its mark when the listing never shows
 *  its run: a turn that short is over by then, and the listing is right. */
const HANDOFF_GRACE_MS = 20_000;

/** Whether the row renders inside the drawer's sheet rather than the aside:
 *  there the rename is an inline card, because a dialog over a drawer is a
 *  dialog over a dialog. */
const ConversationSheetContext = createContext(false);

export function RenameConversationForm({
  value,
  originalTitle,
  onChange,
  onCancel,
  onSubmit,
}: {
  value: string;
  originalTitle: string;
  onChange: (value: string) => void;
  onCancel: () => void;
  onSubmit: () => void;
}) {
  const t = useTranslations("chat");
  const common = useTranslations("common");
  return (
    <form
      data-conversation-rename
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          onCancel();
        }
      }}
    >
      <Label className="block">
        <span className="sr-only">{t("conversationTitle")}</span>
        <Input
          aria-label={t("rename")}
          autoFocus
          onFocus={(event) => event.currentTarget.select()}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          maxLength={255}
          required
        />
      </Label>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onCancel}>
          {common("cancel")}
        </Button>
        <Button type="submit" disabled={!value.trim() || value.trim() === originalTitle.trim()}>
          {common("save")}
        </Button>
      </DialogFooter>
    </form>
  );
}

// An empty participant list can also be permanent. Reserve a face without
// a looping animation or borrowing the current composer's identity.
function PendingConversationAvatar({ large = false }: { large?: boolean }) {
  return (
    <span
      aria-hidden
      data-conversation-placeholder
      className={cn("bg-foreground/5 inline-flex rounded-full", large ? "size-9" : "size-7")}
    />
  );
}

function ConversationItem({
  layout,
  conversation,
  isActive,
  onSelect,
  onDelete,
  onArchive,
  onUnarchive,
  onRename,
  onShare,
  onMoveProject,
  onFavourite,
  shared = false,
  onLeave,
}: ConversationItemProps) {
  const t = useTranslations("chat");
  const tTime = useTranslations("time");
  const inSheet = useContext(ConversationSheetContext);
  const userId = useAuthStore((state) => state.user?.id);
  const canManage =
    !conversation.project_id || conversation.user_id == null || conversation.user_id === userId;
  const statusEditable = mayChangeStatus(conversation, userId);
  const favouriteItem = (
    <DropdownMenuItem onSelect={() => onFavourite(conversation.is_favourite !== true)}>
      <Star className={cn("h-4 w-4", conversation.is_favourite && "text-warning fill-current")} />
      {conversation.is_favourite ? t("unfavourite") : t("favourite")}
    </DropdownMenuItem>
  );
  const locale = useLocale();
  const rowId = useId();
  const [showMenu, setShowMenu] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  const [editTitle, setEditTitle] = useState(conversation.title || "");
  const renaming = useRef(false);
  const actionsButton = useRef<HTMLButtonElement>(null);
  const returnToActions = useRef(false);
  const focusActions = useCallback(() => {
    // The aside hides when the shell folds the list, and the rail takes its
    // place beside it: focus lands on the rail's Expand, not on a control
    // inside a hidden list.
    const sidebar = actionsButton.current?.closest<HTMLElement>("[data-conversation-sidebar]");
    const target = sidebar?.hidden
      ? sidebar.parentElement?.querySelector<HTMLButtonElement>("[data-conversation-expand]")
      : actionsButton.current;
    target?.focus({ preventScroll: true });
  }, []);
  useLayoutEffect(() => {
    if (!isEditing && returnToActions.current) {
      returnToActions.current = false;
      focusActions();
    }
  }, [isEditing, focusActions]);

  const handleRename = () => {
    if (editTitle.trim() && editTitle.trim() !== (conversation.title ?? "").trim()) {
      onRename(editTitle.trim());
    }
    setIsEditing(false);
  };

  const displayTitle = conversation.title || t("newConversation");
  const unread = conversation.unread === true && !isActive;
  // Who the thread is with. The listing names the agents its runs went to; the
  // open thread whose first run has not been listed yet is with the agent the
  // composer addressed, which the console already knows - so no row falls back
  // to a generic mark. The agent is the one addressed when the thread was
  // opened: picking another agent afterwards addresses the next message, it
  // does not rewrite who the thread is with.
  const selectedAgentId = useAgentSelectionStore((state) => state.selectedAgentId);
  const { agents: catalog } = useAgents({ includeArchived: true });
  // The agent addressed when this thread was opened, captured on activation:
  // picking another agent afterwards addresses the next message, it does not
  // rewrite who the thread is with. Adjusting state during render keeps the
  // capture in the same commit as the activation.
  const [prevActive, setPrevActive] = useState(isActive);
  const [openedWith, setOpenedWith] = useState<string | null>(() =>
    isActive ? selectedAgentId : null,
  );
  if (prevActive !== isActive) {
    setPrevActive(isActive);
    setOpenedWith(isActive ? selectedAgentId : null);
  }
  const addressed =
    isActive && !conversation.agents?.length && openedWith
      ? catalog.find((agent) => agent.id === openedWith)
      : undefined;
  const agents =
    conversation.agents?.length || !addressed
      ? (conversation.agents ?? [])
      : [
          {
            id: addressed.id,
            slug: addressed.slug,
            name: addressed.name,
            has_avatar: addressed.has_avatar ?? false,
            avatar_color: addressed.avatar_color,
          },
        ];
  // The server's word, or this tab's own when it is the one waiting: a short turn
  // can begin and end between two listings, and the thread asked in must not
  // look idle for it.
  const workingHere = useWorkingStore((state) => state.since[conversation.id]);
  const waiting = useWorkingStore((state) => state.waiting[conversation.id]);
  const tTools = useTranslations("pages.runs");
  const finishedAt = useWorkingStore((state) => state.finishedAt[conversation.id]);
  const finishedRuns = useWorkingStore((state) => state.finishedRuns[conversation.id]);
  const serverSince = conversation.running_since;
  const listedWorking =
    !!serverSince &&
    (conversation.running_run_ids
      ? conversation.running_run_ids.some((id) => !finishedRuns?.[id])
      : !finishedAt || Date.parse(serverSince) > Date.parse(finishedAt));
  const hasFinishedRun = conversation.running_run_ids?.some((id) => finishedRuns?.[id]);
  // The listed start may belong to a finished run in a mixed, stale response.
  const runningSince = workingHere ?? (hasFinishedRun ? undefined : (serverSince ?? undefined));
  const running = !!workingHere || listedWorking;
  // The server's word, the same way: a run parked on a question in another tab
  // or on another device waits here too. This tab's own mark wins while it has
  // one; a park older than a turn this tab finished is a stale word for a run
  // that has since gone on, so it reads the same guard the running one does.
  const serverWaiting =
    conversation.waiting_status != null &&
    (!finishedAt ||
      (conversation.waiting_since != null &&
        Date.parse(conversation.waiting_since) > Date.parse(finishedAt)))
      ? conversation.waiting_status
      : null;
  const waitingStatus = waiting ?? serverWaiting;
  // A thread this tab left mid-answer keeps its own mark until the listing has
  // the run - then the listing speaks for it, and polls it to its end - or until
  // long enough that a turn the listing never saw has surely finished.
  const handedOff = useWorkingStore((state) => conversation.id in state.handedOff);
  const settleWorking = useWorkingStore((state) => state.settle);
  const listed = conversation.running_since != null;
  useEffect(() => {
    if (!handedOff) return;
    if (listed) {
      settleWorking(conversation.id);
      return;
    }
    const timer = setTimeout(() => settleWorking(conversation.id), HANDOFF_GRACE_MS);
    return () => clearTimeout(timer);
  }, [handedOff, listed, conversation.id, settleWorking]);
  const agentLabel = useConversationAgentLabel(agents, conversation.coding_agents ?? []);

  const avatar = (
    <span className="relative shrink-0">
      {layout === "compact" && !inSheet ? (
        <MessageSquare className="text-muted-foreground size-4" aria-hidden />
      ) : agents.length > 0 || conversation.coding_agents?.length ? (
        <ConversationAgents
          agents={agents}
          codingAgents={conversation.coding_agents}
          showName={false}
          size={inSheet ? "md" : "row"}
          compact={inSheet}
          unframed
        />
      ) : (
        <PendingConversationAvatar large={inSheet} />
      )}
      {unread && (
        <span
          role="status"
          aria-label={t("sidebar.unread")}
          className="unread-dot ring-background absolute -top-px -right-px h-2 w-2 rounded-full ring-2"
        />
      )}
    </span>
  );

  if (inSheet && isEditing)
    return (
      <div className="bg-card border-border space-y-3 rounded-xl border p-3">
        <h3 className="text-sm font-medium">{t("rename")}</h3>
        <RenameConversationForm
          value={editTitle}
          originalTitle={conversation.title ?? ""}
          onChange={setEditTitle}
          onCancel={() => setIsEditing(false)}
          onSubmit={handleRename}
        />
      </div>
    );

  return (
    <div
      data-conversation-layout={layout}
      className={cn(
        "group relative flex min-h-14 min-w-0 cursor-pointer items-center gap-1 rounded-lg p-1 transition-colors",
        isActive ? "bg-accent" : "hover:bg-foreground/5",
        layout === "compact" && "gap-2 rounded-lg py-2",
        layout === "comfortable" && "my-1 gap-3 rounded-xl py-3",
        inSheet && "min-h-12 py-1",
      )}
      // The row's text is pointer-events-none over the inset button, so a
      // click on the title lands on the row, not the button: the row itself
      // selects, and the button is the keyboard/AT target whose click
      // bubbles here. Menu and dialog clicks stop propagation below.
      onClick={onSelect}
    >
      <button
        type="button"
        aria-label={unread ? `${displayTitle} · ${t("sidebar.unread")}` : displayTitle}
        aria-describedby={`${rowId}-metadata`}
        title={displayTitle}
        aria-current={isActive ? "page" : undefined}
        className="focus-visible:outline-ring absolute inset-0 rounded-xl outline-none focus-visible:outline-2 focus-visible:outline-offset-[-2px]"
      />
      {avatar}
      {/* Titles lead scanning; identity and activity share the quieter second line.
          The actions take no width of their own: they show over the row's end,
          and the text fades out beneath them while they do. */}
      <div
        className={cn(
          "pointer-events-none relative min-w-0 flex-1",
          inSheet
            ? "pr-11"
            : "touch:row-actions-fade group-focus-within:row-actions-fade group-hover:row-actions-fade group-has-data-[state=open]:row-actions-fade",
        )}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          {/* A fork keeps its source's title and agent, so without this the
                two rows differ only in their time. */}
          {conversation.forked_from && (
            <span
              role="img"
              aria-label={t("sidebar.forkOf", {
                title: conversation.forked_from.title || t("untitledFork"),
              })}
              title={t("sidebar.forkOf", {
                title: conversation.forked_from.title || t("untitledFork"),
              })}
              className="text-muted-foreground shrink-0"
            >
              <GitBranch className="h-3 w-3" aria-hidden />
            </span>
          )}
          {/* Only work under way is marked: To do drawn as a hollow circle read as
              a radio button, and the Done band already says what its rows are. */}
          {conversation.work_status === "in_progress" && (
            <span
              role="img"
              aria-label={t("workStatus.mark", {
                status: t(`workStatus.${conversation.work_status}`),
              })}
              title={t(`workStatus.${conversation.work_status}`)}
              className="shrink-0"
            >
              <WorkStatusIcon status={conversation.work_status} className="size-3.5" />
            </span>
          )}
          <span
            id={`${rowId}-title`}
            className={cn(
              "text-sm leading-5",
              layout === "comfortable" || inSheet ? "line-clamp-2" : "truncate",
              unread ? "text-foreground font-semibold" : "font-normal",
              !unread && (isActive ? "text-foreground" : "text-foreground/80"),
            )}
          >
            {displayTitle}
          </span>
          {conversation.origin === "api" && (
            <span className="border-border text-muted-foreground shrink-0 rounded border px-1 font-mono text-[10px] leading-4">
              {t("sidebar.apiBadge")}
            </span>
          )}
        </div>
        <p
          id={`${rowId}-metadata`}
          className={cn(
            "text-muted-foreground mt-0.5 truncate text-xs leading-4",
            layout === "compact" && !waitingStatus && !running && "hidden",
          )}
        >
          {waitingStatus ? (
            tTools("toolState", { status: waitingStatus })
          ) : running ? (
            <RunningFor key={runningSince} since={runningSince} />
          ) : (
            <>
              {agentLabel && <>{agentLabel} · </>}
              {timeAgo(conversation.updated_at || conversation.created_at, tTime, locale)}
            </>
          )}
        </p>
      </div>

      <DropdownMenu open={showMenu} onOpenChange={setShowMenu} modal={false}>
        <DropdownMenuTrigger asChild>
          <Button
            ref={actionsButton}
            variant="ghost"
            size="sm"
            aria-label={t("conversationActions")}
            aria-describedby={`${rowId}-title`}
            className={cn(
              // Over the row's end rather than in a slot of its own, so the
              // title has the width whenever the actions are not wanted, and
              // stacked over the row's own button.
              "text-muted-foreground hover:text-foreground absolute top-1/2 right-1.5 h-7 w-7 -translate-y-1/2 p-0 opacity-0 transition-opacity duration-[var(--duration-fast)]",
              "touch:opacity-100 group-focus-within:opacity-100 group-hover:opacity-100",
              "data-[state=open]:opacity-100",
              inSheet && "size-11",
            )}
            onClick={(e) => e.stopPropagation()}
          >
            <MoreVertical className="h-4 w-4" />
          </Button>
        </DropdownMenuTrigger>
        {/* Portalled, but React still bubbles its clicks through the row, which
            would open the conversation. */}
        <DropdownMenuContent
          align="end"
          sideOffset={4}
          collisionPadding={12}
          className="min-w-48"
          onClick={(e) => e.stopPropagation()}
          onCloseAutoFocus={(event) => {
            // Keep focus in the rename dialog when selecting Rename closes the menu.
            if (!renaming.current) return;
            renaming.current = false;
            event.preventDefault();
          }}
        >
          {shared ? (
            <>
              {statusEditable && <WorkStatusSubmenu conversation={conversation} />}
              {favouriteItem}
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="text-destructive focus:bg-destructive/10 focus:text-destructive data-[highlighted]:bg-destructive/10"
                onSelect={() => onLeave?.()}
              >
                <LogOut className="h-4 w-4" />
                {t("leaveShared")}
              </DropdownMenuItem>
            </>
          ) : (
            <>
              {canManage && (
                <DropdownMenuItem
                  onSelect={() => {
                    renaming.current = true;
                    returnToActions.current = inSheet;
                    setEditTitle(conversation.title || "");
                    setIsEditing(true);
                  }}
                >
                  <Pencil className="h-4 w-4" />
                  {t("rename")}
                </DropdownMenuItem>
              )}
              {/* Not for a project's chat: who reads it is the project's to say,
                  and the server refuses a share of one. */}
              {!conversation.project_id && (
                <DropdownMenuItem onSelect={onShare}>
                  <Share2 className="h-4 w-4" />
                  {t("share")}
                </DropdownMenuItem>
              )}
              {statusEditable && <WorkStatusSubmenu conversation={conversation} />}
              <DropdownMenuItem onSelect={onMoveProject}>
                <ProjectAvatar name={conversation.project_id ?? t("moveToProject")} />
                {conversation.project_id ? t("removeFromProject") : t("moveToProject")}
              </DropdownMenuItem>
              {/* In the menu as well as on the row: the hover control does not
                  exist on a touch screen until something is long-pressed. */}
              {favouriteItem}
              {canManage && (
                <>
                  {conversation.is_archived ? (
                    <DropdownMenuItem onSelect={onUnarchive}>
                      <ArchiveRestore className="h-4 w-4" />
                      {t("restore")}
                    </DropdownMenuItem>
                  ) : (
                    <DropdownMenuItem onSelect={onArchive}>
                      <Archive className="h-4 w-4" />
                      {t("archive")}
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    className="text-destructive focus:bg-destructive/10 focus:text-destructive data-[highlighted]:bg-destructive/10"
                    onSelect={onDelete}
                  >
                    <Trash2 className="h-4 w-4" />
                    {t("delete")}
                  </DropdownMenuItem>
                </>
              )}
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {/* A dialog, not the row's own editor: the list folds away under a
          resize, and a dialog is a portal, so an unfinished rename survives
          the fold with its focus and its draft. */}
      <Dialog open={isEditing} onOpenChange={setIsEditing}>
        <DialogContent
          mobilePresentation="sheet"
          className="sm:max-w-sm"
          aria-describedby={undefined}
          onClick={(event) => event.stopPropagation()}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            focusActions();
          }}
        >
          <DialogHeader>
            <DialogTitle>{t("rename")}</DialogTitle>
          </DialogHeader>
          <RenameConversationForm
            value={editTitle}
            originalTitle={conversation.title ?? ""}
            onChange={setEditTitle}
            onCancel={() => setIsEditing(false)}
            onSubmit={handleRename}
          />
        </DialogContent>
      </Dialog>
    </div>
  );
}

type ConversationView = "active" | "archived";

interface ConversationListProps {
  agentsPosition: NonNullable<ChatListLayout["agents"]>;
  flat?: boolean;
  layout?: SidebarLayout;
  conversations: Conversation[];
  total: number;
  view: ConversationView;
  onViewChange: (view: ConversationView) => void;
  /** Whether a search or an agent is narrowing the list right now. */
  isFiltered: boolean;
  onClearFilters: () => void;
  currentConversationId: string | null;
  isLoading: boolean;
  onSelect: (id: string) => void;
  onDelete: (id: string) => void;
  onArchive: (id: string) => void;
  onUnarchive: (id: string) => void;
  onFavourite: (id: string, favourite: boolean) => void;
  onRename: (id: string, title: string) => void;
  onNavigate?: () => void;
  onLoadMore?: () => void;
  /** Whether the list is newest-activity first, so it can be read by day. */
  datedOrder: boolean;
  /** Other people's threads shared with the reader. */
  shared?: Conversation[];
  onLeaveShared?: (id: string) => void;
  /** Laid out by the chats' bands, or gathered under the agent that answered. */
  mode: ChatListMode;
  /** A new chat with this agent answering, from the Agents section above the list. */
  onStartWith?: (agentId: string) => void;
}

/**
 * A thread at work, in place of when it last moved: a spinner and how long the
 * run has been going, counted here between the listing's reads.
 */
export function RunningFor({ since }: { since: string | undefined }) {
  const t = useTranslations("chat.steps");
  const started = useMemo(() => (since === undefined ? undefined : new Date(since)), [since]);
  const elapsed = useTurnElapsed(started, true);
  return (
    <span className="text-foreground/80 inline-flex items-center gap-1">
      <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
      {elapsed === null ? t("working") : t("workingFor", { duration: formatElapsed(elapsed, t) })}
    </span>
  );
}

/** An icon in the list's header: square, quiet until pointed at. */
const HEADER_ICON =
  "text-foreground/85 hover:text-foreground size-8 shrink-0 rounded-lg touch:size-11 [&_svg]:size-4";

/** The bands a dated list falls into, newest first. */
const AGES = ["today", "yesterday", "week", "month", "older"] as const;
type Age = (typeof AGES)[number];

/**
 * Threads by how long ago they were last active, in the order they arrived.
 *
 * Calendar days in the reader's own time, not 24-hour windows: something from
 * last night is "Yesterday" at nine in the morning.
 */
export function byAge(
  conversations: Conversation[],
  now: Date = new Date(),
): { age: Age; rows: Conversation[] }[] {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = 86_400_000;
  const ageOf = (conversation: Conversation): Age => {
    const at = new Date(conversation.updated_at || conversation.created_at).getTime();
    if (at >= startOfToday) return "today";
    if (at >= startOfToday - day) return "yesterday";
    if (at >= startOfToday - 7 * day) return "week";
    if (at >= startOfToday - 30 * day) return "month";
    return "older";
  };
  const groups = new Map<Age, Conversation[]>();
  for (const conversation of conversations) {
    const age = ageOf(conversation);
    groups.set(age, [...(groups.get(age) ?? []), conversation]);
  }
  return AGES.filter((age) => groups.has(age)).map((age) => ({ age, rows: groups.get(age)! }));
}

/** One band of the list: what heads it, and the threads under it. */
interface Band {
  key: string;
  heading: string | null;
  icon: "star" | "unread" | "shared" | "project" | "agent" | "done" | null;
  /** The agent an agent band is named for; its face heads the band. */
  agent?: ConversationAgent;
  rows: Conversation[];
}

/**
 * The threads started in a project, one band per project, in the order the list
 * reached them - so the project worked in most recently comes first.
 *
 * A project the reader can no longer see still heads its threads, under a
 * generic name: they are the reader's own chats, and hiding them would lose them.
 */
export function byProject(
  conversations: Conversation[],
  names: ReadonlyMap<string, string>,
  unnamed: string,
): { inProjects: Band[]; outside: Conversation[] } {
  const bands = new Map<string, Band>();
  const outside: Conversation[] = [];
  for (const conversation of conversations) {
    const projectId = conversation.project_id;
    if (!projectId) {
      outside.push(conversation);
      continue;
    }
    const band = bands.get(projectId) ?? {
      key: `project:${projectId}`,
      heading: names.get(projectId) ?? unnamed,
      icon: "project" as const,
      rows: [],
    };
    band.rows.push(conversation);
    bands.set(projectId, band);
  }
  return { inProjects: [...bands.values()], outside };
}

/**
 * The threads gathered under the agent that answered them, one band per agent,
 * in the order the list reached them - so the agent with the newest thread
 * heads the list. A thread that names several agents sits under the first.
 *
 * A thread no agent has answered yet, a new chat before its first run, has no
 * agent to head it: it goes in a last band of its own.
 */
export function byAgent(conversations: Conversation[], unnamed: string): Band[] {
  const bands = new Map<string, Band>();
  const withoutAgent: Conversation[] = [];
  for (const conversation of conversations) {
    const agent = conversation.agents?.[0];
    if (!agent) {
      withoutAgent.push(conversation);
      continue;
    }
    const band = bands.get(agent.id) ?? {
      key: `agent:${agent.id}`,
      heading: agent.name,
      icon: "agent",
      agent,
      rows: [],
    };
    band.rows.push(conversation);
    bands.set(agent.id, band);
  }
  return [
    ...bands.values(),
    ...(withoutAgent.length > 0
      ? [{ key: "agent:none", heading: unnamed, icon: null, rows: withoutAgent }]
      : []),
  ];
}

/**
 * The list, split into the starred run at the top and everything else.
 *
 * A split of what arrived rather than a filter over it: the server has
 * already put the favourites first - it has to, because the list is paged and
 * a favourite sorted into page two by recency would sit under fifty threads
 * that are not (#929) - so this reads the run off the front and heads it.
 *
 * One band, not two: the rest of the list keeps the heading it always had,
 * which is the count above it. A second "Everything else" would be a label on
 * the absence of a label.
 *
 * Not in the archived view. A star survives archiving, but the band is the
 * active list's, and a band inside the archive would be a second place to
 * look for what archiving just moved.
 */
function useBands(
  conversations: Conversation[],
  currentConversationId: string | null,
  isArchivedView: boolean,
  datedOrder: boolean,
  shared: Conversation[] = [],
  groupProjects = true,
  flat = false,
): Band[] {
  const t = useTranslations("chat");
  const ts = useTranslations("chat.sidebar");
  // The names a project band is headed with. Every project the reader works in
  // fits one page; one they lost access to is headed generically by `byProject`.
  const { projects } = useProjects({ limit: 100, enabled: !flat });
  const names = useMemo(
    () => new Map(projects.map((project) => [project.id, project.name])),
    [projects],
  );
  return useMemo((): Band[] => {
    if (flat) {
      const unique = new Map(
        [...conversations, ...(isArchivedView ? [] : shared)].map((row) => [row.id, row]),
      );
      const rows = [...unique.values()].sort(
        (a, b) =>
          Date.parse(b.updated_at ?? b.created_at) - Date.parse(a.updated_at ?? a.created_at) ||
          a.id.localeCompare(b.id),
      );
      return rows.length ? [{ key: "flat", heading: null, icon: null, rows }] : [];
    }
    // Channel participation can also put a direct share in the ordinary list.
    // Use the shared row once, retaining its reader controls in every band.
    const sharedRows = isArchivedView ? [] : shared;
    const sharedIds = new Set(sharedRows.map((conversation) => conversation.id));
    const listedRows = conversations.filter((conversation) => !sharedIds.has(conversation.id));
    const unread = isArchivedView
      ? []
      : [...listedRows, ...sharedRows].filter(
          (conversation) =>
            conversation.unread === true && conversation.id !== currentConversationId,
        );
    const remaining = listedRows.filter((conversation) => !unread.includes(conversation));
    const sharedRemaining = sharedRows.filter((conversation) => !unread.includes(conversation));
    const firstOther = remaining.findIndex((conversation) => conversation.is_favourite !== true);
    const ownStarred = isArchivedView
      ? []
      : remaining.slice(0, firstOther === -1 ? remaining.length : firstOther);
    const starred = [
      ...ownStarred,
      ...sharedRemaining.filter((conversation) => conversation.is_favourite === true),
    ];
    const isDone = (conversation: Conversation) => conversation.work_status === "done";
    // Finished work goes to the bottom, folded, rather than out of the list: it
    // is still there to be found. Unread, starred and project chats keep their
    // bands, which say more about them than that they are done (#3745).
    const ordinaryShared = sharedRemaining.filter(
      (conversation) => conversation.is_favourite !== true && !isDone(conversation),
    );
    const { inProjects, outside } =
      isArchivedView || !groupProjects
        ? { inProjects: [], outside: remaining.slice(ownStarred.length) }
        : byProject(remaining.slice(ownStarred.length), names, ts("unnamedProject"));
    const ownRest = remaining.slice(ownStarred.length);
    const rest = isArchivedView ? ownRest : outside.filter((conversation) => !isDone(conversation));
    const done = isArchivedView
      ? []
      : [
          ...outside.filter(isDone),
          ...sharedRemaining.filter(
            (conversation) => conversation.is_favourite !== true && isDone(conversation),
          ),
        ];
    return [
      ...(unread.length > 0
        ? [{ key: "unread", heading: ts("unreadHeading"), icon: "unread" as const, rows: unread }]
        : []),
      ...(starred.length > 0
        ? [{ key: "favourites", heading: t("favourites"), icon: "star" as const, rows: starred }]
        : []),
      // Remaining direct shares, after unread and favourite rows. The archive
      // remains the reader's own listing.
      ...(!isArchivedView && ordinaryShared.length > 0
        ? [
            {
              key: "shared",
              heading: ts("sharedHeading"),
              icon: "shared" as const,
              rows: ordinaryShared,
            },
          ]
        : []),
      ...inProjects,
      // Under the date they were last active, the way a chat product's history
      // reads, when the list is in that order; any other order has no dates to
      // fall into, so it stays one run.
      ...(datedOrder
        ? byAge(rest).map(({ age, rows }) => ({
            key: age,
            heading: ts(`age.${age}`),
            icon: null,
            rows,
          }))
        : rest.length > 0
          ? [{ key: "rest", heading: null, icon: null, rows: rest }]
          : []),
      ...(done.length > 0
        ? [{ key: "done", heading: t("workStatus.done"), icon: "done" as const, rows: done }]
        : []),
    ];
  }, [
    conversations,
    currentConversationId,
    isArchivedView,
    datedOrder,
    shared,
    names,
    t,
    ts,
    groupProjects,
    flat,
  ]);
}

/**
 * The list in agents mode: the starred run first, as in the chats list, then one
 * band per agent. Unread and direct shares have no band here - the dot on a row
 * still says an answer is waiting.
 */
function useAgentBands(
  conversations: Conversation[],
  isArchivedView: boolean,
  shared: Conversation[],
  enabled: boolean,
): Band[] {
  const t = useTranslations("chat");
  const ts = useTranslations("chat.sidebar");
  return useMemo((): Band[] => {
    if (!enabled) return [];
    const sharedRows = isArchivedView ? [] : shared;
    const sharedIds = new Set(sharedRows.map((conversation) => conversation.id));
    const rows = [
      ...conversations.filter((conversation) => !sharedIds.has(conversation.id)),
      ...sharedRows,
    ];
    const starred = rows.filter((conversation) => conversation.is_favourite === true);
    const others = rows.filter((conversation) => conversation.is_favourite !== true);
    return [
      ...(starred.length > 0
        ? [{ key: "favourites", heading: t("favourites"), icon: "star" as const, rows: starred }]
        : []),
      ...byAgent(others, ts("otherAgents")),
    ];
  }, [conversations, isArchivedView, shared, enabled, t, ts]);
}

/**
 * Which bands are drawn folded, and how to flip one.
 *
 * A band somebody folded or opened by hand stays that way. One nobody chose for
 * follows the default: the older bands (`DEFAULT_COLLAPSED_BANDS`) fold only on
 * a long list, and never the newest band on it - a person with nothing from the
 * last two days used to open Chats onto two folded headings and no thread.
 */
function useBandFolds(bands: Band[], loaded: number) {
  const folded = useChatBandsStore((state) => state.folded);
  const opened = useChatBandsStore((state) => state.opened);
  const toggle = useChatBandsStore((state) => state.toggle);
  const newest = bands.find((band) => band.heading !== null)?.key;
  const isFolded = (key: string): boolean => {
    if (folded.includes(key)) return true;
    // Finished chats stay folded until somebody opens them, on any length of list.
    if (key === "done") return !opened.includes(key);
    if (opened.includes(key)) return false;
    return key !== newest && loaded > LONG_LIST && DEFAULT_COLLAPSED_BANDS.includes(key);
  };
  return { isFolded, flip: (key: string) => toggle(key, isFolded(key)) };
}

function ConversationList({
  agentsPosition,
  conversations = [],
  total,
  view,
  onViewChange,
  isFiltered,
  onClearFilters,
  currentConversationId,
  isLoading,
  onSelect,
  onDelete,
  onArchive,
  onUnarchive,
  onFavourite,
  onRename,
  onNavigate,
  onLoadMore,
  datedOrder,
  shared,
  onLeaveShared,
  mode,
  onStartWith,
  flat = false,
  layout = "workspace",
}: ConversationListProps) {
  const t = useTranslations("chat");
  const ts = useTranslations("chat.sidebar");
  const [shareConversationId, setShareConversationId] = useState<string | null>(null);
  const inSheet = useContext(ConversationSheetContext);
  const savedScrollTop = useRef(0);
  const sharedFrom = useRef<string | null>(null);
  const [projectConversationId, setProjectConversationId] = useState<string | null>(null);

  const handleSelect = (id: string) => {
    onSelect(id);
    onNavigate?.();
  };

  const isArchivedView = view === "archived";
  const chatBands = useBands(
    conversations,
    currentConversationId,
    isArchivedView,
    datedOrder,
    shared,
    layout === "workspace",
    flat,
  );
  const agentBands = useAgentBands(conversations, isArchivedView, shared ?? [], mode === "agents");
  const bands = mode === "agents" ? agentBands : chatBands;
  const { isFolded, flip } = useBandFolds(bands, conversations.length);
  const foldedKeys = bands
    .filter((band) => isFolded(band.key))
    .map((band) => band.key)
    .join();

  // Scrolling to the foot is what asks for the next page, and a list with folded
  // bands, or a short first page, has no foot to scroll to - Yesterday then never
  // arrived, and vanished whenever a new chat refreshed the list to its first page.
  // Asked here instead, until the column is full or the list has ended - or the
  // last page drew nothing: rows that land in folded bands add no height, and
  // asking again for every one of them downloaded the whole history.
  const scrollerRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!inSheet || shareConversationId !== null || !scrollerRef.current) return;
    scrollerRef.current.scrollTop = savedScrollTop.current;
    if (sharedFrom.current) {
      const opener = Array.from(
        scrollerRef.current.querySelectorAll<HTMLButtonElement>("[data-conversation-actions]"),
      ).find((button) => button.dataset.conversationActions === sharedFrom.current);
      opener?.focus({ preventScroll: true });
      sharedFrom.current = null;
    }
  }, [inSheet, shareConversationId]);
  const pagedAtHeight = useRef<number | null>(null);
  useEffect(() => {
    const scroller = scrollerRef.current;
    if (scroller === null || isLoading) return;
    const height = scroller.scrollHeight;
    if (height - scroller.clientHeight >= 100 || pagedAtHeight.current === height) return;
    pagedAtHeight.current = height;
    onLoadMore?.();
  }, [conversations.length, foldedKeys, isLoading, onLoadMore]);

  // The band the open conversation lands in opens, once per conversation - a new
  // chat in a folded Today is otherwise a thread you are in that the list hides.
  // Once: folding that band again afterwards is the reader's choice and stays.
  const unfoldedFor = useRef<string | null>(null);
  useEffect(() => {
    if (currentConversationId === null || unfoldedFor.current === currentConversationId) return;
    const band = bands.find((entry) =>
      entry.rows.some((conversation) => conversation.id === currentConversationId),
    );
    if (band === undefined) return;
    unfoldedFor.current = currentConversationId;
    if (isFolded(band.key)) flip(band.key);
  }, [bands, currentConversationId, isFolded, flip]);

  if (inSheet && shareConversationId)
    return (
      <ShareDialog
        conversationId={shareConversationId}
        open
        embedded
        onOpenChange={(open) => {
          if (!open) setShareConversationId(null);
        }}
      />
    );

  const agentSection = onStartWith && !isArchivedView && !isFiltered && !flat && (
    <AgentPresenceSection
      currentConversationId={currentConversationId}
      onOpenConversation={handleSelect}
      onStartWith={(agentId) => {
        onStartWith(agentId);
        onNavigate?.();
      }}
    />
  );
  return (
    <>
      {/* Where the archive is said, since the switch to it now sits behind
          the filter button: a list of old threads with nothing saying so reads
          as the active list gone strange. */}
      {isArchivedView && (
        <div className="text-muted-foreground flex items-center justify-between px-4 pb-2 text-xs">
          <span className="flex items-center gap-1.5">
            <Archive className="h-3.5 w-3.5" aria-hidden />
            {ts("archived")}
          </span>
          <button
            type="button"
            onClick={() => onViewChange("active")}
            className="hover:text-foreground underline-offset-2 hover:underline"
          >
            {ts("backToActive")}
          </button>
        </div>
      )}

      <div
        ref={scrollerRef}
        className="min-h-0 min-w-0 flex-1 scrollbar-thin overflow-y-auto overscroll-contain px-3 pb-3"
        onScroll={(e) => {
          const el = e.currentTarget;
          savedScrollTop.current = el.scrollTop;
          if (!isLoading && el.scrollHeight - el.scrollTop - el.clientHeight < 100) {
            onLoadMore?.();
          }
        }}
      >
        {agentsPosition === "above" && agentSection}
        {isLoading && conversations.length === 0 && !shared?.length ? (
          <div aria-hidden className="px-2">
            {["w-32", "w-24", "w-40", "w-28"].map((width) => (
              <div key={width} className="flex h-9 items-center gap-2">
                <Skeleton className="size-4 shrink-0 rounded" />
                <Skeleton className={cn("h-3", width)} />
              </div>
            ))}
          </div>
        ) : conversations.length === 0 && (shared?.length ?? 0) === 0 ? (
          /* Three sentences, not one. "You have no conversations", "you have
             none archived" and "none of them match this filter" are three
             different situations, and the last one is the only one with an
             action attached to it. */
          <div className="flex flex-col items-center justify-center py-10 text-center">
            <span
              aria-hidden
              className="bg-muted text-muted-foreground mb-4 flex h-12 w-12 items-center justify-center rounded-full"
            >
              {isFiltered ? (
                <SearchX className="h-5 w-5" />
              ) : isArchivedView ? (
                <Archive className="h-5 w-5" />
              ) : (
                <MessageSquare className="h-5 w-5" />
              )}
            </span>
            <p className="text-foreground text-sm font-medium">
              {isFiltered
                ? ts("noMatches")
                : isArchivedView
                  ? ts("noArchived")
                  : t("noConversations")}
            </p>
            <p className="text-muted-foreground mt-1 text-xs">
              {isFiltered
                ? ts("noMatchesHint")
                : isArchivedView
                  ? ts("archivedHint")
                  : t("startNewChat")}
            </p>
            {isFiltered && (
              <Button variant="outline" size="sm" className="mt-3" onClick={onClearFilters}>
                {ts("clearFilters")}
              </Button>
            )}
          </div>
        ) : (
          <div>
            {/* The count says what a filter or the archive narrowed to; on the
                plain list the days are the structure, and a number over them
                is one more thing to read. */}
            {(isFiltered || isArchivedView) && (
              <p className="text-muted-foreground px-2 pb-1 text-xs">
                {ts("counted", { count: total })}
              </p>
            )}
            {bands.map(({ key, heading, icon, agent, rows }) => (
              <div key={key} className="space-y-0.5">
                {heading !== null && (
                  // A heading that folds its band away and opens it again; folded,
                  // it says how many it holds, so nothing hidden goes unmentioned.
                  <button
                    type="button"
                    aria-expanded={!isFolded(key)}
                    onClick={() => flip(key)}
                    className="group/band text-muted-foreground hover:text-foreground focus-visible:ring-ring mt-3 flex min-h-8 w-full min-w-0 items-center gap-2 rounded-md px-2 py-1 text-left text-xs font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-inset"
                  >
                    {icon === "star" && <Star className="h-3.5 w-3.5" aria-hidden />}
                    {icon === "unread" && <Inbox className="h-3.5 w-3.5" aria-hidden />}
                    {icon === "shared" && <Users className="h-3.5 w-3.5" aria-hidden />}
                    {icon === "done" && <WorkStatusIcon status="done" className="size-3.5" />}
                    {icon === "project" && <ProjectAvatar name={heading} />}
                    {icon === "agent" && agent && (
                      <ConversationAgents agents={[agent]} showName={false} size="sm" unframed />
                    )}
                    <span className="min-w-0 flex-1 truncate">{heading}</span>
                    {/* Done keeps its count open too: it is the band people
                        open to check how much they finished. */}
                    {(isFolded(key) || icon === "done") && (
                      <span className="text-muted-foreground/70 tabular-nums">{rows.length}</span>
                    )}
                    <ChevronDown
                      className={cn(
                        "ml-auto h-3.5 w-3.5 shrink-0 transition-transform motion-reduce:transition-none",
                        isFolded(key) && "-rotate-90",
                      )}
                      aria-hidden
                    />
                  </button>
                )}
                {!(heading !== null && isFolded(key)) &&
                  rows.map((conversation) => (
                    <ConversationItem
                      layout={layout}
                      key={conversation.id}
                      conversation={conversation}
                      isActive={conversation.id === currentConversationId}
                      onSelect={() => handleSelect(conversation.id)}
                      onDelete={() => onDelete(conversation.id)}
                      onArchive={() => onArchive(conversation.id)}
                      onUnarchive={() => onUnarchive(conversation.id)}
                      onFavourite={(favourite) => onFavourite(conversation.id, favourite)}
                      onRename={(title) => onRename(conversation.id, title)}
                      onShare={() => {
                        sharedFrom.current = conversation.id;
                        setShareConversationId(conversation.id);
                      }}
                      onMoveProject={() => setProjectConversationId(conversation.id)}
                      shared={
                        conversation.share_permission !== undefined
                          ? conversation.share_permission !== null
                          : shared?.some((entry) => entry.id === conversation.id) === true
                      }
                      onLeave={() => onLeaveShared?.(conversation.id)}
                    />
                  ))}
              </div>
            ))}
          </div>
        )}
        {agentsPosition === "below" && agentSection}
      </div>
      {shareConversationId && (
        <ShareDialog
          key={shareConversationId}
          conversationId={shareConversationId}
          open={!!shareConversationId}
          onOpenChange={(open) => {
            if (!open) setShareConversationId(null);
          }}
        />
      )}
      <ConversationProjectPicker
        conversationId={projectConversationId}
        projectId={
          projectConversationId === null
            ? null
            : (conversations.find((conversation) => conversation.id === projectConversationId)
                ?.project_id ?? null)
        }
        open={projectConversationId !== null}
        onOpenChange={(open) => {
          if (!open) setProjectConversationId(null);
        }}
      />
    </>
  );
}

interface ConversationSidebarProps {
  /** Outside chat, the drawer owns no URL parameters or active thread. */
  drawerVisit?: (key: "id" | "with", id: string) => void;
  className?: string;
  /** Opens a specific search hit, paging to its message when necessary. */
  onSelectSearchResult?: (target: ConversationMessageSearchTarget) => void;
}

/** Chats | Agents: how the list is laid out. A segmented control, one of two pressed. */
function ListModeToggle({
  mode,
  onChange,
}: {
  mode: ChatListMode;
  onChange: (mode: ChatListMode) => void;
}) {
  const ts = useTranslations("chat.sidebar");
  const options: { value: ChatListMode; label: string }[] = [
    { value: "chats", label: ts("modeChats") },
    { value: "agents", label: ts("modeAgents") },
  ];
  return (
    <div
      role="group"
      aria-label={ts("modeLabel")}
      className="bg-muted grid grid-cols-2 gap-0.5 rounded-lg p-0.5"
    >
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={mode === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "focus-visible:ring-ring min-h-8 rounded-md px-2 text-xs font-medium transition-colors outline-none focus-visible:ring-2",
            mode === option.value
              ? "bg-background text-foreground shadow-sm"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function ConversationSidebar({
  className,
  drawerVisit,
  onSelectSearchResult,
}: ConversationSidebarProps) {
  const ts = useTranslations("chat.sidebar");
  const tr = useTranslations("chat.rooms");
  const tc = useTranslations("common");
  const phone = usePhoneLayout();
  const mode = useChatListModeStore((state) => state.mode);
  const setMode = useChatListModeStore((state) => state.setMode);
  const sourcesOpen = useSourcesPanelStore((state) => state.isOpen);
  const filesOpen = useChatPanelStore((state) => state.filesOpen);
  const panelOpen = sourcesOpen || filesOpen;
  const [sourcesOverride, setSourcesOverride] = useState(false);
  const [tight, setTight] = useState(false);
  const sidebar = useRef<HTMLElement>(null);
  // A manual expand sticks while a panel is open: the override only clears
  // once every panel is closed, so the next fresh open collapses again at
  // tight widths. Clearing it on every change would undo the expand the
  // moment a panel opened.
  if (useChanged(panelOpen) && !panelOpen) setSourcesOverride(false);
  useLayoutEffect(() => {
    const container = sidebar.current?.parentElement;
    if (!container) return;
    const measure = () => {
      const width = container.getBoundingClientRect().width;
      setTight(window.innerWidth >= 768 && width > 0 && width < 1240);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(container);
    return () => observer.disconnect();
  }, []);
  const shell = useResponsiveChatShell();
  const automatic = shell?.collapseConversations ?? false;
  // The list starts folded to its rail: the conversation is what a person
  // came for, and somebody with no chats yet opened /chat onto an empty
  // column. Opening it is remembered until they fold it again.
  const userId = useAuthStore((state) => state.user?.id);
  const reader = userId ?? "";
  const expanded = useChatListPreferencesStore((state) => state.expandedByUser[reader] ?? false);
  const setExpanded = useChatListPreferencesStore((state) => state.setExpanded);
  const isCollapsed = !expanded || (panelOpen && tight && !sourcesOverride);
  // The shell folds the list when the workspace leaves no room for it: the
  // rail stands in, and the rail's Expand opens the list as a drawer.
  const grouped = useChatListPreferencesStore((state) =>
    userId ? (state.groupedByUser[userId] ?? true) : true,
  );
  const setGrouped = useChatListPreferencesStore((state) => state.setGrouped);
  const preferences = useListLayout("chat");
  const reader = userId ?? "";
  const isCollapsed = !useChatListPreferencesStore((state) => state.expandedByUser[reader] ?? true);
  const setExpanded = useChatListPreferencesStore((state) => state.setExpanded);
  const [searchOpen, setSearchOpen] = useState(false);
  const [roomDirectoryOpen, setRoomDirectoryOpen] = useState(false);
  const [createdRoom, setCreatedRoom] = useState<Conversation | null>(null);
  const [createdRoomParticipantsOpen, setCreatedRoomParticipantsOpen] = useState(false);
  const mobileSearch = useRef<HTMLButtonElement>(null);
  // Which way the column last moved by somebody's hand. Only that animates: a
  // list restored folded or open on load arrives as it was left.
  const [moved, setMoved] = useState<"folded" | "opened" | null>(null);
  const collapse = () => {
    setMoved("folded");
    setExpanded(reader, false);
  };
  const expand = () => {
    setMoved("opened");
    setExpanded(reader, true);
  };
  const { isOpen, close } = useChatSidebarStore();
  const selectionApi = useAgentSelectionStore.useApi();
  // Seeded from the URL and written back to it, so a reload lands on the list
  // somebody was reading rather than on the default one. Written with
  // `setUrlParam` - a `replaceState`, like `?id=` beside it - because a router
  // navigation per keystroke would re-render the whole chat.
  const pageParams = useSearchParams();
  const searchParams = drawerVisit ? new URLSearchParams() : pageParams;
  const syncParam = (key: string, value: string | null) => {
    if (!drawerVisit) setUrlParam(key, value);
  };
  const [view, setView] = useState<ConversationView>(
    searchParams.get("view") === "archived" ? "archived" : "active",
  );
  const [agentId, setAgentId] = useState<string | null>(() => {
    const filter = searchParams.get("agent");
    // Older Inbox notifications used the starter slug to address the composer.
    return filter === "agenticos" ? null : filter;
  });
  // Hidden unless asked for: an organization key's runs open a conversation
  // each, and a script calling the API every minute buried the chats a person
  // came here for. `?api=show` brings them back.
  const [hideApi, setHideApi] = useState(searchParams.get("api") !== "show");
  const [sort, setSort] = useState<ConversationSort>(() => {
    const fromUrl = searchParams.get("sort");
    return isConversationSort(fromUrl) ? fromUrl : DEFAULT_SORT;
  });
  const [workStatus, setWorkStatus] = useState<BoardColumn | null>(() => {
    const fromUrl = searchParams.get("status");
    return BOARD_COLUMNS.find((column) => column === fromUrl) ?? null;
  });

  const {
    conversations,
    total,
    currentConversationId,
    isListLoading,
    fetchConversations,
    fetchMoreConversations,
    selectConversation,
    deleteConversation,
    archiveConversation,
    unarchiveConversation,
    setFavourite,
    renameConversation,
    startNewChat,
  } = useConversations({
    view,
    agentId,
    hideApi,
    projectScope: grouped && view === "active" ? "exclude" : "include",
    favouritesFirst: grouped,
    workStatus,
    ...splitSort(grouped ? sort : DEFAULT_SORT),
  });
  const projectList = useConversations(
    {
      view,
      agentId,
      hideApi,
      projectScope: "only",
      workStatus,
      ...splitSort(sort),
    },
    view === "active" && grouped,
  );
  const activeProjectRows =
    view === "active"
      ? projectList.conversations.filter(
          (row) => row.project_id !== null && row.project_id !== undefined,
        )
      : [];
  const rows = [
    ...(grouped ? activeProjectRows : []),
    ...conversations.filter((row) => !grouped || view !== "active" || !row.project_id),
  ];
  const fetchMore = useCallback(() => {
    void fetchMoreConversations();
    if (view === "active" && grouped) void projectList.fetchMoreConversations();
  }, [fetchMoreConversations, projectList.fetchMoreConversations, view, grouped]);

  useEffect(() => {
    // The list query runs everywhere. Only chat hydrates a thread from ?id=.
    if (drawerVisit) return;
    const controller = new AbortController();
    void fetchConversations(controller.signal);
    return () => controller.abort();
  }, [drawerVisit, fetchConversations]);

  // Only on the plain active list: an agent or status filter narrows the
  // reader's own threads, and a shared band beside it would ignore that filter.
  const showShared =
    view === "active" &&
    agentId === null &&
    workStatus === null &&
    preferences.layout.shared !== false;
  const sharedState = useSharedConversations(showShared);
  const shared = showShared ? sharedState.items : [];
  const leaveShared = useLeaveSharedConversation();
  const leave = async (id: string) => {
    // A thread left while it is open is one the reader can no longer read.
    if ((await leaveShared(id)) && !drawerVisit && id === currentConversationId) startNewChat();
  };

  // A link to another thread followed from this page - the inbox's "answered
  // while you were away" - is a same-page navigation: nothing remounts, so the
  // effect above never sees the new `?id=`, and the address said one thread while
  // the chat showed another. Acted on only when the address moves, and only when
  // it disagrees: a thread picked here writes `?id=` after it is already open.
  const linkedId = searchParams.get("id");
  const lastLinked = useRef(linkedId);
  useEffect(() => {
    if (lastLinked.current === linkedId) return;
    lastLinked.current = linkedId;
    if (linkedId !== null && linkedId !== currentConversationId) void selectConversation(linkedId);
  }, [linkedId, currentConversationId, selectConversation]);

  const changeView = (next: ConversationView) => {
    setView(next);
    syncParam("view", next === "active" ? null : next);
  };
  const changeAgent = (next: string | null) => {
    setAgentId(next);
    syncParam("agent", next);
  };
  const changeSort = (next: ConversationSort) => {
    setSort(next);
    syncParam("sort", next === DEFAULT_SORT ? null : next);
  };
  const changeHideApi = (next: boolean) => {
    setHideApi(next);
    syncParam("api", next ? null : "show");
  };
  const changeWorkStatus = (next: BoardColumn | null) => {
    setWorkStatus(next);
    syncParam("status", next);
  };
  const clearFilters = () => {
    changeAgent(null);
    changeWorkStatus(null);
    // Back to the default, which hides them - not to "everything".
    changeHideApi(true);
  };

  const layout = sidebarLayout(searchParams.get("sidebar"));
  const listProps = {
    layout,
    agentsPosition:
      preferences.layout.agents ?? (grouped ? ("above" as const) : ("hidden" as const)),
    conversations: rows,
    total: total + (view === "active" && grouped ? projectList.total : 0),
    view,
    onViewChange: changeView,
    // The sort is not a filter: it reorders the same threads, so an empty list
    // under it is empty for some other reason and "clear the filters" would do
    // nothing a reader could see.
    isFiltered: agentId !== null || workStatus !== null,
    onClearFilters: clearFilters,
    currentConversationId,
    isLoading: isListLoading || (view === "active" && grouped && projectList.isListLoading),
    onSelect: selectConversation,
    onDelete: deleteConversation,
    onArchive: archiveConversation,
    onUnarchive: unarchiveConversation,
    onFavourite: setFavourite,
    onRename: renameConversation,
    onLoadMore: fetchMore,
    datedOrder: sort === DEFAULT_SORT && preferences.layout.days !== false,
    flat: !grouped,
    shared,
    onLeaveShared: (id: string) => void leave(id),
    mode,
    onStartWith: (agentId: string) => {
      void startNewChat().then(() => selectionApi.getState().select(agentId));
    },
  };

  const filters = (beside = false, onBoardNavigate?: () => void) => (
    <ConversationFilters
      agentId={agentId}
      onAgentChange={changeAgent}
      sort={grouped ? sort : DEFAULT_SORT}
      sortDisabled={!grouped}
      onSortChange={changeSort}
      hideApi={hideApi}
      onHideApiChange={changeHideApi}
      workStatus={workStatus}
      onWorkStatusChange={changeWorkStatus}
      view={view}
      onViewChange={changeView}
      grouped={grouped}
      sections={preferences.layout}
      customized={preferences.customized}
      onSectionsChange={preferences.onChange}
      onGroupedChange={userId ? (next) => setGrouped(userId, next) : undefined}
      onBoardNavigate={onBoardNavigate}
      compact
      beside={beside}
    />
  );
  // Only a failure is said: the shared threads join the list when they arrive,
  // and a line saying they were on their way sat over every first load.
  const sharedNotice =
    showShared && sharedState.failed ? (
      <p role="alert" className="text-muted-foreground px-4 py-2 text-xs">
        {ts("sharedFailed")}{" "}
        <button
          type="button"
          onClick={sharedState.retry}
          aria-label={ts("retryShared")}
          className="text-foreground underline-offset-2 hover:underline"
        >
          {tc("retry")}
        </button>
      </p>
    ) : null;
  if (drawerVisit) {
    return (
      <ConversationSheetContext.Provider value={true}>
        {sharedNotice}
        <ConversationList
          {...listProps}
          currentConversationId={null}
          onSelect={(id) => drawerVisit("id", id)}
          onStartWith={(id) => drawerVisit("with", id)}
        />
      </ConversationSheetContext.Provider>
    );
  }
  // Folded to its rail, the list keeps only a new chat: search, rooms and the
  // board are a click away once it is opened, and icons over the faces crowded them.
  const toolbar = (afterNewChat?: () => void, column = false) => (
    <div className={cn("flex shrink-0 items-center gap-0.5", column && "flex-col")}>
      {!column && (
        <IconButton
          size="icon"
          aria-label={tr("button")}
          title={tr("button")}
          onClick={() => {
            setRoomDirectoryOpen(true);
            afterNewChat?.();
          }}
          className={HEADER_ICON}
        >
          <DoorOpen />
        </IconButton>
      )}
      {!column && (
        <IconButton
          size="icon"
          aria-label={ts("searchLabel")}
          data-tour="chat-message-search"
          title={ts("searchLabel")}
          onClick={() => setSearchOpen(true)}
          className={HEADER_ICON}
        >
          <Search />
        </IconButton>
      )}
      {!column && filters()}
      {!column && (
        <IconButton
          asChild
          size="icon"
          aria-label={ts("board")}
          title={ts("board")}
          className={HEADER_ICON}
        >
          <Link href={ROUTES.CHAT_BOARD}>
            <SquareKanban />
          </Link>
        </IconButton>
      )}
      <IconButton
        size="icon"
        data-tour={column ? undefined : "chat-start"}
        aria-label={ts("newChat")}
        title={ts("newChat")}
        onClick={() => {
          startNewChat();
          afterNewChat?.();
        }}
        className={HEADER_ICON}
      >
        <SquarePen />
      </IconButton>
      {column && showShared && sharedState.failed && (
        <IconButton
          size="icon"
          aria-label={ts("retryShared")}
          title={ts("sharedFailed")}
          onClick={sharedState.retry}
          className={HEADER_ICON}
        >
          <RefreshCw />
        </IconButton>
      )}
    </div>
  );
  const listModeToggle = <ListModeToggle mode={mode} onChange={setMode} />;
  const searchDialog = (
    <ConversationSearchDialog
      open={searchOpen}
      onOpenChange={setSearchOpen}
      onCloseAutoFocus={(event) => {
        // The returning drawer can mount while the search dialog is still
        // closing. Restore focus after the search focus scope releases it.
        if (isOpen && mobileSearch.current) {
          event.preventDefault();
          mobileSearch.current.focus({ preventScroll: true });
        }
      }}
      onSelect={(id) => {
        selectConversation(id);
        close();
      }}
      onSelectResult={(target) => {
        if (onSelectSearchResult) onSelectSearchResult(target);
        else selectConversation(target.conversationId);
        close();
      }}
    />
  );

  return (
    <>
      {!phone && (isCollapsed || automatic) && (
        <CollapsedSidebar
          {...listProps}
          toolbar={toolbar(undefined, true)}
          onExpand={() => {
            if (automatic) {
              useChatSidebarStore.getState().open();
            } else {
              expand();
              setSourcesOverride(true);
            }
          }}
          className={cn(moved === "folded" && !automatic && "chat-list-fold", className)}
        />
      )}
      {!phone && !isCollapsed && (
        <aside
          ref={sidebar}
          data-conversation-sidebar={layout}
          hidden={automatic}
          inert={automatic}
          style={{ display: automatic ? "none" : undefined }}
          className={cn(
            "bg-sidebar-secondary hidden min-h-0 w-64 shrink-0 flex-col md:flex xl:w-72",
            layout === "compact" && "xl:w-64",
            layout === "comfortable" && "w-72 xl:w-80",
            layout === "workspace" && "w-72",
            moved === "opened" && "chat-list-open",
            className,
          )}
        >
          <div
            className="flex h-14 shrink-0 items-center gap-1 pr-2 pl-4"
            data-tauri-drag-region="deep"
          >
            <h2 data-tauri-drag-region className="min-w-0 flex-1 truncate text-sm font-semibold">
              {ts("title")}
            </h2>
            {toolbar()}
            <IconButton
              size="icon"
              onClick={collapse}
              aria-label={ts("collapse")}
              title={ts("collapse")}
              className={HEADER_ICON}
            >
              <ChevronLeft />
            </IconButton>
          </div>
          <div className="shrink-0 px-3 pt-2 pb-2">{listModeToggle}</div>
          {sharedNotice}
          <ConversationList {...listProps} />
        </aside>
      )}

      {searchDialog}
      {shell?.drawerList &&
        createPortal(
          <ConversationSheetContext.Provider value={true}>
            {sharedNotice}
            <ConversationList
              {...listProps}
              onNavigate={() => useSidebarStore.getState().close()}
            />
          </ConversationSheetContext.Provider>,
          shell.drawerList,
        )}

      {roomDirectoryOpen && (
        <RoomDirectoryDialog
          open={roomDirectoryOpen}
          onOpenChange={setRoomDirectoryOpen}
          onSelectConversation={(conversation) => {
            void selectConversation(conversation.id);
            close();
          }}
          onCreated={(conversation) => {
            void selectConversation(conversation.id);
            setCreatedRoom(conversation);
            setCreatedRoomParticipantsOpen(true);
            close();
          }}
        />
      )}
      {createdRoomParticipantsOpen && createdRoom && (
        <RoomParticipantsDialog
          key={createdRoom.id}
          conversationId={createdRoom.id}
          conversation={createdRoom}
          open={createdRoomParticipantsOpen}
          onOpenChange={(open) => {
            setCreatedRoomParticipantsOpen(open);
            if (!open) setCreatedRoom(null);
          }}
        />
      )}

      <Sheet open={isOpen} onOpenChange={close}>
        <SheetContent
          side="left"
          className="w-96 max-w-[calc(100%_-_1rem)] px-0"
          initialFocusRef={mobileSearch}
          restoreFocus={!searchOpen}
          onEscapeKeyDown={(event) => {
            // Let the inline rename form cancel before the sheet handles Escape.
            if (
              event.target instanceof HTMLElement &&
              event.target.closest("[data-conversation-rename]")
            ) {
              event.preventDefault();
            }
          }}
        >
          <SheetHeader className="block shrink-0 space-y-2 px-3 pt-1.5 pb-3">
            <div className="flex items-center gap-0.5">
              <SheetTitle className="min-w-0 flex-1 truncate ps-1">{ts("title")}</SheetTitle>
              {toolbar(close)}
              <SheetClose onClick={close} className="size-11" />
            </div>
            <div className="flex items-center gap-2">
              <Button
                ref={mobileSearch}
                type="button"
                variant="outline"
                aria-haspopup="dialog"
                className="text-muted-foreground h-11 min-w-0 flex-1 justify-start gap-2 rounded-xl px-3 text-start font-normal"
                onClick={() => setSearchOpen(true)}
              >
                <Search aria-hidden />
                <span className="truncate">{ts("searchLabel")}</span>
              </Button>
              <Button
                type="button"
                data-tour="chat-start"
                className="h-11 shrink-0 gap-1.5 rounded-xl px-3"
                onClick={() => {
                  startNewChat();
                  close();
                }}
              >
                <SquarePen aria-hidden />
                {ts("newChat")}
              </Button>
            </div>
          </SheetHeader>
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            <div className="shrink-0 px-3 pt-2 pb-2">{listModeToggle}</div>
            {sharedNotice}
            <ConversationSheetContext.Provider value={true}>
              <ConversationList {...listProps} onNavigate={close} />
            </ConversationSheetContext.Provider>
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
}

/**
 * The narrow rail: the agents in their presence rings, then the loaded chats,
 * each revealing its name on focus or hover.
 */
function CollapsedSidebar({
  conversations,
  shared = [],
  currentConversationId,
  isLoading,
  onLoadMore,
  datedOrder,
  mode,
  onSelect,
  onStartWith,
  view,
  isFiltered,
  agentsPosition,
  toolbar,
  onExpand,
  className,
}: Pick<
  ConversationListProps,
  | "conversations"
  | "view"
  | "currentConversationId"
  | "isLoading"
  | "onSelect"
  | "onLoadMore"
  | "datedOrder"
  | "shared"
  | "mode"
  | "onStartWith"
  | "isFiltered"
  | "agentsPosition"
> & {
  toolbar: ReactNode;
  onExpand: () => void;
  className?: string;
}) {
  const ts = useTranslations("chat.sidebar");
  const isArchivedView = view === "archived";
  const chatBands = useBands(
    conversations,
    currentConversationId,
    isArchivedView,
    datedOrder,
    shared,
  );
  const agentBands = useAgentBands(conversations, isArchivedView, shared ?? [], mode === "agents");
  const bands = mode === "agents" ? agentBands : chatBands;
  const { isFolded, flip } = useBandFolds(bands, conversations.length);

  return (
    <div
      data-conversation-sidebar="collapsed"
      className={cn(
        "bg-sidebar-secondary hidden min-h-0 w-12 min-w-0 shrink-0 flex-col lg:flex",
        className,
      )}
    >
      {/* Match the expanded list's header so collapsing keeps its controls aligned. */}
      <div className="flex h-14 shrink-0 items-center justify-center" data-tauri-drag-region="deep">
        <IconButton
          size="icon"
          onClick={onExpand}
          data-conversation-expand
          aria-label={ts("expand")}
          title={ts("expand")}
          className={HEADER_ICON}
        >
          <ChevronRight />
        </IconButton>
      </div>
      <div className="flex shrink-0 justify-center py-2">{toolbar}</div>
      <div
        className="flex min-h-0 min-w-0 flex-1 scrollbar-none flex-col items-center gap-0.5 overflow-y-auto overscroll-contain py-1"
        onScroll={(e) => {
          const el = e.currentTarget;
          if (!isLoading && el.scrollHeight - el.scrollTop - el.clientHeight < 100) {
            onLoadMore?.();
          }
        }}
      >
        {/* The same Agents section the open list leads with, as faces. */}
        {onStartWith && view !== "archived" && !isFiltered && agentsPosition !== "hidden" && (
          <AgentPresenceRail
            currentConversationId={currentConversationId}
            onOpenConversation={onSelect}
            onStartWith={onStartWith}
          />
        )}
        {isArchivedView && (
          <span
            title={ts("archived")}
            aria-label={ts("archived")}
            role="img"
            className="text-muted-foreground flex h-8 w-10 items-center justify-center"
          >
            <Archive className="h-3.5 w-3.5" aria-hidden />
          </span>
        )}
        {bands.map(({ key, heading, icon, agent, rows }, index) => {
          const folded = heading !== null && isFolded(key);
          return (
            <div key={key} className="flex flex-col items-center gap-0.5">
              {heading !== null && (
                // The band's heading, shrunk to its mark: the list's icon where it
                // has one, a short rule where it has a date. It folds the band in
                // both places, because it is the same setting.
                <button
                  type="button"
                  aria-expanded={!folded}
                  aria-label={heading}
                  title={heading}
                  onClick={() => flip(key)}
                  className="text-muted-foreground hover:text-foreground flex h-7 w-10 items-center justify-center rounded-md transition-colors"
                >
                  {icon === "star" ? (
                    <Star className="h-3.5 w-3.5" aria-hidden />
                  ) : icon === "unread" ? (
                    <Inbox className="h-3.5 w-3.5" aria-hidden />
                  ) : icon === "shared" ? (
                    <Users className="h-3.5 w-3.5" aria-hidden />
                  ) : icon === "project" ? (
                    <ProjectAvatar name={heading} />
                  ) : icon === "agent" && agent ? (
                    <ConversationAgents
                      agents={[agent]}
                      showName={false}
                      size="sm"
                      unframed
                      compact
                    />
                  ) : (
                    <span
                      aria-hidden
                      className={cn(
                        "h-px w-4 bg-current opacity-40",
                        index === 0 && !isArchivedView && "opacity-0",
                      )}
                    />
                  )}
                </button>
              )}
              {!folded &&
                rows.map((conversation) => (
                  <RailFace
                    key={conversation.id}
                    conversation={conversation}
                    active={conversation.id === currentConversationId}
                    onSelect={onSelect}
                  />
                ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** One chat's face and its current status, if there is one. */
function RailFace({
  conversation,
  active,
  onSelect,
}: {
  conversation: Conversation;
  active: boolean;
  onSelect: (id: string) => void;
}) {
  const t = useTranslations("chat");
  const ts = useTranslations("chat.sidebar");
  // The row's own reading of "working": this tab's mark, or the listing's runs
  // that this tab has not already seen finish.
  const workingHere = useWorkingStore((state) => conversation.id in state.since);
  const waiting = useWorkingStore((state) => state.waiting[conversation.id] !== undefined);
  const finishedRuns = useWorkingStore((state) => state.finishedRuns[conversation.id]);
  const running =
    workingHere || (conversation.running_run_ids ?? []).some((id) => !finishedRuns?.[id]);
  const unread = conversation.unread === true && !active;
  const title = conversation.title || t("newConversation");
  return (
    <IconTooltip label={title}>
      <button
        type="button"
        onClick={() => onSelect(conversation.id)}
        aria-label={title}
        aria-current={active ? "page" : undefined}
        className={cn(
          "relative flex size-11 shrink-0 items-center justify-center rounded-lg transition-colors",
          active ? "bg-accent" : "hover:bg-foreground/5",
        )}
      >
        <span className="relative flex">
          {conversation.agents?.length || conversation.coding_agents?.length ? (
            <ConversationAgents
              agents={conversation.agents}
              codingAgents={conversation.coding_agents}
              showName={false}
              size="md"
              compact
              unframed
            />
          ) : (
            <PendingConversationAvatar large />
          )}
          {unread ? (
            <span
              role="status"
              aria-label={ts("unread")}
              className="unread-dot ring-sidebar absolute -top-px -right-px h-2 w-2 rounded-full ring-2"
            />
          ) : waiting ? (
            <span
              role="status"
              aria-label={ts("railWaiting")}
              className="bg-warning ring-sidebar absolute -top-px -right-px h-2 w-2 rounded-full ring-2"
            />
          ) : running ? (
            <span
              role="status"
              aria-label={ts("railWorking")}
              className="bg-sidebar absolute -right-1 -bottom-1 grid size-3.5 place-items-center rounded-full"
            >
              <Loader2 className="text-muted-foreground size-3 animate-spin" aria-hidden />
            </span>
          ) : null}
        </span>
      </button>
    </IconTooltip>
  );
}
