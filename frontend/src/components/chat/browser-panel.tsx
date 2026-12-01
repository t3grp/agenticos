"use client";

import { Play, X } from "lucide-react";
import { useEffect } from "react";
import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils";

import { useShell } from "@/hooks/use-shell";
import { isDesktopShell } from "@/lib/desktop/shell";
import { NativeBrowser } from "./native-browser";
import { ChatWorkspaceFrame } from "./chat-workspace-frame";
import { useChatWorkspace } from "./chat-workspace-context";
import { useLiveBrowse } from "@/hooks/use-live-browse";
import {
  isRunning,
  latestBrowserTabs,
  withLivePreview,
  type Browse,
  type BrowserProtection,
} from "@/lib/browse";
import { useBrowserPanelStore, type BrowseSurface } from "@/stores/browser-panel-store";
import {
  browseSurface,
  selectedWorkspaceBrowse,
  workspaceStartReason,
  type WorkspaceStartAccess,
} from "@/lib/workspace-panels";
import { WorkspaceEmpty } from "./workspace-empty";
import type { PageComment } from "./browser-comment";
import { BrowserTabs } from "./browser-tabs";
import { BrowserWindow } from "./browser-window";

const NO_SURFACES: ReadonlyMap<string, BrowseSurface> = new Map();

/** One selected browse beside the chat, or full screen when space is limited. */
export function BrowserPanel({
  browses,
  onProtected,
  onComment,
  onResume,
  surfaces = NO_SURFACES,
  access,
  onStart,
  panelId,
}: {
  browses: Browse[];
  onProtected?: (protection: BrowserProtection) => void;
  onResume?: () => void;
  /** Where a comment on the page goes - the conversation's composer. */
  onComment?: (comment: PageComment) => void;
  surfaces?: ReadonlyMap<string, BrowseSurface>;
  access?: WorkspaceStartAccess;
  onStart?: (surface: BrowseSurface, url?: string) => void;
  panelId?: string;
}) {
  const openCallId = useBrowserPanelStore((state) => state.openCallId);
  const surface = useBrowserPanelStore((state) => state.surface);
  if (surface !== "browser" && surface !== "computer") return null;
  // The browse somebody opened, by id - never "the running one". A view that
  // followed whichever browse advanced last would swap page under a reader the
  // moment the other one moved.
  const candidates = browses.filter(
    (browse) =>
      browseSurface(browse, surfaces) === surface && (openCallId !== null || !browse.nativeId),
  );
  const tabs = surface === "browser" ? latestBrowserTabs(candidates) : [];
  const streamed = selectedWorkspaceBrowse(browses, surfaces, surface, openCallId);
  // Mounted only with something to show, so a conversation that is not
  // browsing opens no live view and holds no socket for one.
  return streamed === null ? (
    <WorkspaceEmpty
      key={surface}
      panelId={panelId}
      surface={surface}
      reason={access ? workspaceStartReason(access, surface) : "unknown"}
      onStart={onStart}
    />
  ) : (
    <OpenBrowser
      key={streamed.callId}
      streamed={streamed}
      onProtected={onProtected}
      tabs={tabs}
      onComment={onComment}
      onResume={onResume}
      surface={surface}
      onStart={access && workspaceStartReason(access, surface) === null ? onStart : undefined}
    />
  );
}

/** A stable selected browse; changing layout keeps its socket and native page mounted. */
function OpenBrowser({
  streamed,
  onProtected,
  tabs,
  onComment,
  onResume,
  surface,
  onStart,
}: {
  streamed: Browse;
  onProtected?: (protection: BrowserProtection) => void;
  tabs: Browse[];
  onResume?: () => void;
  onComment?: (comment: PageComment) => void;
  surface: BrowseSurface;
  onStart?: (surface: BrowseSurface, url?: string) => void;
}) {
  const forget = useBrowserPanelStore((state) => state.close);
  const workspace = useChatWorkspace();
  const close = workspace?.shared ? workspace.close : forget;
  const open = useBrowserPanelStore((state) => state.open);
  const shell = useShell();
  const t = useTranslations("browse");
  const chat = useTranslations("chat");
  const credentials = useTranslations("browserCredentials");
  const workspaceT = useTranslations("chat.workspace");
  const running = isRunning(streamed);
  const visible =
    !workspace?.shared ||
    (workspace.activePanel === "browser" && workspace.environment !== "browser");
  const live = useLiveBrowse(
    streamed.runId ?? "",
    streamed.callId,
    Boolean(streamed.runId) && visible,
    onProtected,
  );
  // The chat owns completion; the live view supplies its cached final picture.
  const mine = running && live.browse?.callId === streamed.callId;
  const browse = withLivePreview(streamed, live.browse);
  const holding = Boolean(browse.heldBy);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!visible) return;
      // While a person holds the browser, Escape is a key for the page.
      const target = event.target;
      if (
        event.defaultPrevented ||
        (target instanceof HTMLElement && target.closest('[role="menu"], [role="dialog"]'))
      )
        return;
      if (event.key === "Escape" && !holding) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [close, holding, visible]);

  return (
    <ChatWorkspaceFrame>
      {({ fullscreen, toggleFullscreen }) => {
        const content = (() => {
          if (
            !browse.outputProtected &&
            browse.nativeId &&
            isDesktopShell(shell) &&
            shell.window === "main"
          )
            return (
              <NativeBrowser
                id={browse.nativeId}
                onClose={close}
                onCloseTab={() => {
                  forget();
                  close();
                }}
                fullscreen={fullscreen}
                onToggleFullscreen={workspace?.shared ? undefined : toggleFullscreen}
                showPanelClose={!workspace?.shared}
              />
            );
          if (!browse.outputProtected && browse.nativeId)
            return (
              <div className="flex h-full flex-col items-center justify-center gap-4 p-6">
                <p>{t("nativeDesktopOnly")}</p>
                <button type="button" onClick={close}>
                  {chat("browserClose")}
                </button>
              </div>
            );
          return (
            <BrowserWindow
              key={streamed.callId}
              waitForFit
              browse={browse}
              onProtected={live.protect}
              surface={surface}
              control={
                mine && live.status === "live"
                  ? { canControl: live.canControl, canRemember: live.canRemember, send: live.send }
                  : null
              }
              maximized={fullscreen}
              onMaximize={workspace?.shared ? undefined : toggleFullscreen}
              maximizeLabel={chat(fullscreen ? "browserDock" : "browserMaximize")}
              onClose={
                browse.outputProtected && tabs.length > 0
                  ? undefined
                  : workspace?.shared
                    ? undefined
                    : close
              }
              newTabHref={
                streamed.runId ? `/browse/${streamed.runId}/${streamed.callId}` : undefined
              }
              onComment={onComment}
            />
          );
        })();
        return (
          <>
            {!running && (
              <div className="border-border text-muted-foreground flex items-center gap-3 border-b px-3 py-2 text-xs">
                <span title={workspaceT("lastViewHint")} className="flex-1">
                  {workspaceT("lastView")}
                </span>
                {surface === "computer" && onStart && (
                  <button
                    type="button"
                    onClick={() => onStart("computer")}
                    className="hover:text-foreground font-medium"
                  >
                    {workspaceT("startComputer")}
                  </button>
                )}
              </div>
            )}
            {tabs.length > 0 && (
              <BrowserTabs
                tabs={tabs}
                selected={streamed.callId}
                onSelect={(tab) => open(tab.callId)}
              >
                {browse.outcome && browse.resumable && onResume && (
                  <button
                    type="button"
                    onClick={onResume}
                    className="hover:bg-muted flex shrink-0 items-center gap-1.5 rounded-lg px-2 py-2 text-xs"
                  >
                    <Play className="size-3" aria-hidden />
                    {chat("browserResume")}
                  </button>
                )}
                {!workspace?.shared && (
                  <button
                    type="button"
                    aria-label={
                      browse.outputProtected ? credentials("closeView") : chat("browserClose")
                    }
                    title={browse.outputProtected ? credentials("closeView") : chat("browserClose")}
                    onClick={close}
                    className="text-muted-foreground hover:bg-muted hover:text-foreground flex size-7 shrink-0 items-center justify-center rounded-md"
                  >
                    <X className="size-3.5" aria-hidden />
                  </button>
                )}
              </BrowserTabs>
            )}
            <div
              key={browse.nativeId ? "native" : streamed.callId}
              className={cn("min-h-0 flex-1", !browse.nativeId && "tab-panel")}
              data-state="active"
            >
              {content}
            </div>
          </>
        );
      }}
    </ChatWorkspaceFrame>
  );
}
