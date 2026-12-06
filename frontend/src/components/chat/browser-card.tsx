"use client";

import { toolLookupName } from "@/lib/tool-identity";

import { createContext, useContext, useEffect, useRef } from "react";

import { Maximize2, Monitor, PanelRightClose } from "lucide-react";
import { useTranslations } from "next-intl";

import { useShell } from "@/hooks/use-shell";
import { isDesktopShell } from "@/lib/desktop/shell";
import { useLiveBrowse } from "@/hooks/use-live-browse";
import {
  DESKTOP_TOOLS,
  recordedBrowserPage,
  turnBrowseVisits,
  isRunning,
  latestBrowserTabs,
  withLivePreview,
  type Browse,
  type BrowserProtection,
} from "@/lib/browse";
import { cn } from "@/lib/utils";
import { useBrowserPanelStore, type BrowseSurface } from "@/stores/browser-panel-store";
import { selectedWorkspaceBrowse } from "@/lib/workspace-panels";
import type { ToolCall } from "@/types";
import type { PageComment } from "./browser-comment";
import { BrowserWindow, hostOf } from "./browser-window";
import { BrowserVisit } from "./browser-visit";
import { useCurrentBrowserAdmission } from "./current-browser-admission";
import { useChatWorkspace } from "./chat-workspace-context";

/** The browses running in this chat, and where a comment on one of their pages goes. */
const LiveBrowses = createContext<{
  browses: Browse[];
  onProtected?: (protection: BrowserProtection) => void;
  onComment?: (comment: PageComment) => void;
  surfaces?: ReadonlyMap<string, BrowseSurface>;
}>({ browses: [] });

function isDesktop(call: ToolCall): boolean {
  return DESKTOP_TOOLS.has(toolLookupName(call));
}

/** Hands the chat's live browses to the turns that made them. */
export const LiveBrowsesProvider = LiveBrowses.Provider;

/** Browser transcript links and computer previews associated with this turn. */
export function TurnBrowses({ calls }: { calls: ToolCall[] }) {
  const { browses: live, onComment } = useContext(LiveBrowses);
  const workspace = useChatWorkspace();
  const t = useTranslations("chat");
  const visits = turnBrowseVisits(calls, live);
  if (visits.length === 0) return null;
  const hasInline = visits.some(
    ({ browse }) =>
      browse &&
      !browse.navigable &&
      !browse.nativeId &&
      !(browse.environmentId && workspace?.environmentPanels.includes("desktop")),
  );
  return (
    <div
      className={cn(
        hasInline
          ? "grid w-full min-w-0 gap-2 py-1"
          : "flex min-w-0 flex-wrap items-center justify-start gap-2 py-1",
        hasInline && (visits.length > 1 ? "md:grid-cols-2" : "max-w-3xl"),
      )}
      data-browser-visits
    >
      {visits.map(({ id, call, browse }) =>
        browse ? (
          browse.environmentId &&
          !browse.navigable &&
          !browse.nativeId &&
          workspace?.environmentPanels.includes("desktop") ? (
            <button
              key={id}
              type="button"
              onClick={(event) => workspace.openEnvironment("desktop", event.currentTarget)}
              className="text-muted-foreground hover:text-foreground flex items-center gap-2 rounded-lg border px-3 py-2 text-sm"
            >
              <Monitor className="size-4" aria-hidden />
              {t("computerLineUsed")}
            </button>
          ) : browse.navigable || browse.nativeId || browse.outputProtected ? (
            <BrowserLink key={id} browse={browse} />
          ) : (
            <InlineBrowser
              key={id}
              browse={browse}
              surface={isDesktop(call) ? "computer" : "browser"}
              onComment={onComment}
            />
          )
        ) : (
          <RecordedBrowse key={id} call={call} />
        ),
      )}
    </div>
  );
}

/** A browse from an earlier turn: where it went, and the way there. */
function RecordedBrowse({ call }: { call: ToolCall }) {
  const t = useTranslations("chat");
  const openCurrent = useCurrentBrowserAdmission();
  if (!isDesktop(call))
    return (
      <BrowserVisit
        {...recordedBrowserPage(call)}
        onOpen={openCurrent ?? undefined}
        openLabel={openCurrent ? t("browserOpenCurrent") : undefined}
      />
    );
  return (
    <div className="text-muted-foreground flex items-center gap-2 py-1 text-xs">
      <Monitor className="size-4" aria-hidden />
      {t("computerLineUsed")}
    </div>
  );
}

/**
 * One browse as a browser under the message: a fixed-ratio window that grows and
 * shrinks with the conversation, the page laid out at its size.
 *
 * The live socket is this window's while it shows the browse, and is let go while
 * the same browse is open in the side panel - one view of a tab holds one socket.
 */
function InlineBrowser({
  browse: streamed,
  onComment,
  surface,
}: {
  browse: Browse;
  onComment?: (comment: PageComment) => void;
  surface: BrowseSurface;
}) {
  const t = useTranslations("chat");
  const workspaceT = useTranslations("chat.workspace");
  const { browses, surfaces = new Map(), onProtected } = useContext(LiveBrowses);
  const open = useBrowserPanelStore((state) => state.open);
  const toggle = useBrowserPanelStore((state) => state.toggle);
  const choice = useBrowserPanelStore((state) => state.surface);
  const callId = useBrowserPanelStore((state) => state.openCallId);
  const selected = choice === "browser" || choice === "computer" ? choice : null;
  const workspace = useChatWorkspace();
  const expanded =
    selectedWorkspaceBrowse(browses, surfaces, selected, callId)?.callId === streamed.callId &&
    (!workspace?.shared || workspace.activePanel === "browser");
  const running = isRunning(streamed);
  const live = useLiveBrowse(
    streamed.runId ?? "",
    streamed.callId,
    Boolean(streamed.runId) && !expanded,
    onProtected,
  );
  // The live view's copy while the browse runs: it knows who holds the browser
  // and whether this person may, which the conversation's stream does not say.
  const mine = running && live.browse?.callId === streamed.callId;
  const browse = withLivePreview(streamed, live.browse);
  return (
    <div className="border-border bg-background aspect-[16/11] w-full min-w-0 overflow-hidden rounded-2xl border shadow-sm">
      {expanded && surface === "computer" ? (
        <button
          type="button"
          onClick={() => open(streamed.callId, surface)}
          className="text-muted-foreground hover:text-foreground flex h-full w-full flex-col items-center justify-center gap-2 text-sm"
        >
          <Maximize2 className="size-5" aria-hidden />
          {workspaceT("openComputer")}
        </button>
      ) : expanded ? (
        <button
          type="button"
          onClick={() => toggle(streamed.callId)}
          aria-expanded
          title={t("browserClose")}
          className="text-muted-foreground hover:text-foreground flex h-full w-full flex-col items-center justify-center gap-2 text-sm"
        >
          <PanelRightClose className="size-5" aria-hidden />
          {t("browserShownInPanel", { host: hostOf(browse.url) ?? t("browserHeading") })}
        </button>
      ) : (
        <BrowserWindow
          waitForFit
          browse={browse}
          onProtected={live.protect}
          surface={surface}
          control={
            mine && live.status === "live"
              ? { canControl: live.canControl, canRemember: live.canRemember, send: live.send }
              : null
          }
          maximizeLabel={t("browserOpenPanel")}
          onMaximize={() => open(streamed.callId, surface)}
          // The panel menu's "Open beside the chat" opens the same browse on
          // the same surface: without it a computer preview lands in the
          // Browser pane (#3730 renamed the menu hook and the merge dropped
          // the surface argument).
          onOpenPanel={() => open(streamed.callId, surface)}
          newTabHref={streamed.runId ? `/browse/${streamed.runId}/${streamed.callId}` : undefined}
          onComment={onComment}
        />
      )}
    </div>
  );
}

/** A compact transcript entry that toggles its browser side panel. */
function BrowserLink({ browse }: { browse: Browse }) {
  const t = useTranslations("browserCredentials");
  const open = useBrowserPanelStore((state) => state.open);
  const toggle = useBrowserPanelStore((state) => state.toggle);
  const selected = useBrowserPanelStore((state) => state.openCallId === browse.callId);
  const workspace = useChatWorkspace();
  if (browse.outputProtected || browse.credentialPlanId) {
    return (
      <BrowserVisit
        url={null}
        title={t(browse.outputProtected ? "protectedTitle" : "reviewDestination")}
        onOpen={() => open(browse.callId)}
      />
    );
  }
  const owned = Boolean(
    browse.environmentId &&
    !browse.nativeId &&
    workspace?.shared &&
    workspace.environmentPanels.includes("browser"),
  );
  const expanded = owned
    ? workspace?.activePanel === "browser" && workspace.environment === "browser"
    : selected &&
      (!workspace?.shared ||
        (workspace.activePanel === "browser" && workspace.environment !== "browser"));
  const page = recordedBrowserPage({ args: { url: browse.url }, result: undefined });
  return (
    <BrowserVisit
      url={page.url}
      title={browse.title}
      expanded={expanded}
      onOpen={() => {
        if (owned && workspace) {
          if (expanded) workspace.close();
          else workspace.openEnvironment("browser");
          return;
        }
        if (expanded) toggle(browse.callId);
        else open(browse.callId);
      }}
    />
  );
}

/** Open each running browser session once, without overriding a reader's selection or closure. */
export function BrowserPanelAutoOpen({ browses }: { browses: Browse[] }) {
  const workspace = useChatWorkspace();
  const newest = latestBrowserTabs(browses).at(-1);
  const opened = useRef(new Set<string>());
  const panel = useBrowserPanelStore.useApi();
  const shell = useShell();
  const callId = newest?.callId;
  const session = newest?.runId ?? callId;
  const running = newest ? isRunning(newest) : false;
  const managed = !newest?.nativeId && workspace?.environmentPanels.includes("browser");
  const supported =
    !managed && (!newest?.nativeId || (isDesktopShell(shell) && shell.window === "main"));
  useEffect(() => {
    if (!callId || !session || !running || !supported || opened.current.has(session)) return;
    opened.current.add(session);
    if (panel.getState().openCallId === null) panel.getState().open(callId, "browser", true);
  }, [callId, session, running, supported, panel]);
  return null;
}
