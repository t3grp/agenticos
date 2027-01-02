"use client";
import { useCaptainEnabled, useRoomsEnabled } from "@/hooks/use-organizations";
import { SidebarPins } from "@/components/explore/catalog";

/**
 * The primary navigation: a column on the left, present at all times.
 *
 * It replaces a top nav bar, and the reason is not taste. The platform has
 * eleven destinations across four concerns, and a horizontal bar cannot hold
 * them - which is why half of them had ended up behind dropdowns and the other
 * half (Agents, Skills, Activity) had fallen out of the primary nav entirely,
 * reachable only from a mobile drawer nobody opens on a desktop. A column has
 * room to show every destination at once, grouped, with the group label doing
 * the work a dropdown was doing badly.
 *
 * Below `md` it is not rendered here at all: the same links appear in the
 * existing slide-over, because a fixed column is most of a phone screen.
 *
 * What it shows is filtered by permission. That is presentation, never
 * enforcement - the server refuses regardless - but a Viewer given a link to a
 * page that will only refuse them has been told to try something that cannot
 * work. While permissions are loading `can()` answers false, so the sidebar
 * reveals entries rather than briefly offering ones about to disappear.
 */

import { useConsolePresentation } from "@/components/settings/console-experience-provider";
import { useEffect, useRef } from "react";

import { useMenuSidebarToggle } from "@/hooks/use-menu-sidebar-toggle";
import { scrollWithin } from "@/lib/scroll-within";
import Link, { useLinkStatus } from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import { Check, Loader2, PanelLeftClose, PanelLeftOpen, Pin } from "lucide-react";

import { ConnectionHealthCount } from "@/components/layout/connection-health-count";
import { NavMore } from "@/components/layout/nav-more";

import { BrandLink } from "@/components/layout/brand-link";
import { pathInCurrentLocale } from "@/lib/locale-routing";
import { stripLocale } from "@/lib/active-route";
import { SidebarSearch } from "@/components/layout/sidebar-search";
import { SidebarShell } from "@/components/layout/sidebar-shell";
import { useResponsiveChatShell } from "./responsive-chat-shell";
import { useMounted } from "@/hooks/use-mounted";
import { usePhoneLayout } from "@/hooks/use-phone-layout";
import { useMotionReady } from "@/hooks/use-motion-ready";
import { CaptainCount, InboxCount } from "@/components/inbox/inbox-count";
import { useNavPins } from "@/hooks/use-nav-pins";
import { UnreadChatsCount, UnreadRoomsCount } from "@/components/inbox/unread-count";
import { usePermissions } from "@/hooks/use-permissions";
import { buildNavLayout, navItemId } from "@/lib/nav-pins";
import { cn, isAppAdmin } from "@/lib/utils";
import { useAuthStore, useSidebarStore } from "@/stores";
import { NAV_GROUPS, isActive, navItemVisible, type NavItem } from "@/lib/nav-sections";

export { NAV_GROUPS, isActive, navSectionFor, type NavDomain } from "@/lib/nav-sections";

function NavLink({
  item,
  onNavigate,
  collapsed = false,
}: {
  item: NavItem;
  onNavigate?: () => void;
  collapsed?: boolean;
}) {
  const pathname = usePathname();
  const t = useTranslations("nav");
  const active = item.exact ? stripLocale(pathname) === item.href : isActive(pathname, item.href);
  const label = t(item.labelKey);

  return (
    <Link
      href={pathInCurrentLocale(pathname, item.href)}
      onClick={onNavigate}
      data-tour={item.dataTour}
      aria-current={active ? "page" : undefined}
      // On the rail the label is the only thing naming this destination, so it
      // moves to `title` and `aria-label` rather than disappearing - a column
      // of eleven unlabelled icons is a column nobody can read.
      title={collapsed ? label : undefined}
      aria-label={collapsed ? label : undefined}
      className={cn(
        "sidebar-nav-link touch:min-h-11 focus-visible:ring-ring relative flex shrink-0 items-center rounded-lg text-sm font-normal transition-colors duration-[var(--duration-fast)] outline-none focus-visible:ring-2 focus-visible:ring-inset",
        // One row height in both states, so collapsing the column moves no icon
        // up or down - the rail is the same list with its words taken away.
        collapsed ? "touch:min-w-11 h-9 w-9 justify-center" : "h-9 gap-2.5 px-2.5",
        // Selected is a neutral raised pill with a dark label. Section hues live
        // on the page's own tile, not here: a column of coloured pills competed
        // with the content it points at.
        active
          ? "bg-accent text-foreground font-medium"
          : "text-foreground/80 hover:bg-foreground/5 hover:text-foreground",
      )}
    >
      <NavIcon icon={item.icon} />
      {collapsed ? null : <span className="flex-1 truncate">{label}</span>}
      {item.count === "inbox" && <InboxCount collapsed={collapsed} />}
      {item.count === "captain" && <CaptainCount collapsed={collapsed} />}
      {item.count === "connectionHealth" && <ConnectionHealthCount collapsed={collapsed} />}
      {item.count === "chat" && <UnreadChatsCount collapsed={collapsed} />}
      {item.count === "rooms" && <UnreadRoomsCount collapsed={collapsed} />}
      {active && !collapsed && <Check className="phone-choice-check hidden" aria-hidden />}
    </Link>
  );
}

/**
 * The entry's icon, turning while the page it opens is on its way: the click
 * answers where it was made, beside the bar along the top edge.
 */
function NavIcon({ icon: Icon }: { icon: NavItem["icon"] }) {
  const { pending } = useLinkStatus();
  return pending ? (
    <Loader2 className="size-[18px] shrink-0 animate-spin motion-reduce:animate-none" aria-hidden />
  ) : (
    <Icon className="h-[18px] w-[18px] shrink-0" strokeWidth={1.75} aria-hidden />
  );
}

/**
 * The link list on its own, so the desktop column and the mobile slide-over
 * cannot drift into offering different destinations.
 *
 * Pins and the current page are grouped by the More-panel sections, then More.
 */
export function SidebarNav({
  chatOnly = false,
  embeddedChats = false,
  onNavigate,
  mobileDrawer = false,
  collapsed = false,
}: {
  onNavigate?: () => void;
  mobileDrawer?: boolean;
  collapsed?: boolean;
  chatOnly?: boolean;
  embeddedChats?: boolean;
}) {
  const nav = useRef<HTMLElement>(null);
  const pathname = usePathname();
  useEffect(() => {
    const list = nav.current;
    if (!list) return;
    let touched = false;
    const keep = () => {
      if (touched) return;
      const active = list.querySelector<HTMLElement>('[aria-current="page"]');
      if (active) scrollWithin(active, "nearest", "instant");
    };
    keep();
    // Projects and the setup card arrive after the first render and push the
    // lower groups down, past the current page on a short screen. Keep that page
    // in view as the list grows, until the person scrolls or clicks in it.
    const stop = () => {
      touched = true;
    };
    const grows = new ResizeObserver(keep);
    grows.observe(list);
    const events = ["wheel", "touchstart", "pointerdown", "keydown"] as const;
    for (const name of events) list.addEventListener(name, stop, { passive: true });
    return () => {
      grows.disconnect();
      for (const name of events) list.removeEventListener(name, stop);
    };
  }, [chatOnly, collapsed, pathname]);
  const { can, hiddenNavigationItems, isLoaded } = usePermissions();
  const { user } = useAuthStore();
  const { pinnedIds, ready, toggle } = useNavPins();
  const roomsEnabled = useRoomsEnabled();
  const captainEnabled = useCaptainEnabled();
  const t = useTranslations("nav");

  const { navigation, problem, retry } = useConsolePresentation();
  const experience = useTranslations("consoleExperience.presentation");
  const common = useTranslations("common");
  if (problem)
    return (
      <div role="alert" className="space-y-2 px-3 py-4 text-sm">
        <p>{experience("loadError")}</p>
        <button type="button" className="text-primary underline underline-offset-4" onClick={retry}>
          {common("retry")}
        </button>
      </div>
    );
  // The role's allowed entries narrow the pinned layout, the way the
  // presentation narrows the group list upstream: an entry the role may not
  // see is not pinnable, not current, and not in More.
  const allowed = navigation === null ? null : new Set(navigation);
  const isVisible = (item: NavItem) =>
    (roomsEnabled || item.labelKey !== "rooms") &&
    (captainEnabled || item.labelKey !== "captain") &&
    (allowed === null || allowed.has(item.labelKey)) &&
    navItemVisible(item, can, hiddenNavigationItems, isLoaded);
  const { fixed, pinned, current, sidebarSections, more } = buildNavLayout({
    pinnedIds,
    pathname,
    isAdmin: isAppAdmin(user),
    isVisible,
  });
  // Phone chat mode (upstream): only conversations and the inbox, whatever
  // is pinned - the drawer switch is how the rest comes back. Embedded
  // chats already list conversations below, so only the inbox row remains.
  const chatItems = chatOnly
    ? NAV_GROUPS.flatMap((group) => group.items).filter(
        (item) =>
          ((!embeddedChats && item.labelKey === "chat") ||
            item.labelKey === "rooms" ||
            item.labelKey === "inbox") &&
          isVisible(item),
      )
    : null;

  return (
    <nav
      ref={nav}
      aria-label={t("primary")}
      // On a touch screen a folded heading is already a 40px row; the gap on
      // top of it spaced headings 54px apart against 42px links.
      className={cn(
        "touch:gap-0 flex flex-col gap-3",
        chatOnly ? "shrink-0 pb-2" : "py-3",
        collapsed ? "items-center px-2" : "px-3",
      )}
    >
      {chatItems ? (
        chatItems.map((item) => (
          <NavLink key={item.href} item={item} onNavigate={onNavigate} collapsed={collapsed} />
        ))
      ) : (
        <>
          {fixed.map((item) => (
            <NavLink key={item.href} item={item} onNavigate={onNavigate} collapsed={collapsed} />
          ))}
          {sidebarSections.map((section, sectionIndex) => (
            <div
              key={section.labelKey ?? `unlabelled-${sectionIndex}`}
              data-nav-section={section.labelKey ?? `unlabelled-${sectionIndex}`}
              className={cn(
                "flex flex-col gap-0.5",
                section.labelKey === null && sectionIndex > 0 && !collapsed && "mt-1 border-t pt-1",
              )}
            >
              {collapsed
                ? sectionIndex > 0 && (
                    <div aria-hidden className="bg-border mx-auto my-1 h-px w-6" />
                  )
                : section.labelKey && (
                    <div
                      role="heading"
                      aria-level={2}
                      className="text-muted-foreground flex h-7 items-center px-2.5 text-xs font-medium"
                    >
                      {t(section.labelKey)}
                    </div>
                  )}
              {section.items.map((item) => {
                const isCurrent = current && navItemId(item) === navItemId(current);
                if (!isCurrent) {
                  return (
                    <NavLink
                      key={item.href}
                      item={item}
                      onNavigate={onNavigate}
                      collapsed={collapsed}
                    />
                  );
                }
                return (
                  <div
                    key={item.href}
                    data-unpinned
                    className={cn("relative flex items-center", collapsed ? "w-9" : "w-full")}
                  >
                    <NavLink item={item} onNavigate={onNavigate} collapsed={collapsed} />
                    <button
                      type="button"
                      onClick={() => toggle(navItemId(item))}
                      disabled={!ready}
                      aria-label={t("pinItem", { item: t(item.labelKey) })}
                      title={t("pinItem", { item: t(item.labelKey) })}
                      className={cn(
                        "text-muted-foreground hover:text-foreground focus-visible:ring-ring touch:min-h-11 touch:min-w-11 absolute flex items-center justify-center rounded-md outline-none focus-visible:ring-2",
                        collapsed ? "-top-1 -right-1 size-4" : "right-1 size-7",
                      )}
                    >
                      <Pin className={collapsed ? "size-3" : "size-4"} aria-hidden />
                    </button>
                  </div>
                );
              })}
              {!collapsed && section.items.some((item) => item.labelKey === "explore") && (
                <SidebarPins onNavigate={onNavigate} />
              )}
            </div>
          ))}
          <NavMore
            sections={more}
            pinnedIds={pinned.map(navItemId)}
            currentId={current ? navItemId(current) : null}
            pinsReady={ready}
            onToggle={toggle}
            onNavigate={onNavigate}
            mobileDrawer={mobileDrawer}
            collapsed={collapsed}
          />
        </>
      )}
    </nav>
  );
}

/**
 * Whether the column is drawn as icons. Too narrow for it at all, it is always
 * a rail that opens as a drawer; where the chat prefers the rail, the chat's
 * own remembered choice decides; everywhere else the stored preference does.
 */
export function navigationCollapsed({
  automatic,
  preferRail,
  stored,
  chatExpanded,
}: {
  automatic: boolean;
  preferRail: boolean;
  stored: boolean;
  chatExpanded: boolean;
}): boolean {
  if (automatic) return true;
  return preferRail ? !chatExpanded : stored;
}

export function AppSidebar() {
  const responsive = useResponsiveChatShell();
  const t = useTranslations("nav");
  // The stored value only after mount. `persist` reads `localStorage`
  // synchronously, so the browser's first render already knows the column was
  // collapsed while the server rendered it expanded - two different trees,
  // which React reports as a hydration mismatch and repairs by rebuilding.
  // Both first renders agree on "expanded" now, and the rail arrives one
  // render later. The width transition waits for the first painted frame, so
  // that arrival is a jump rather than an animation somebody watches on every
  // reload, while a collapse somebody makes - or the chat's own, on arriving
  // there - slides.
  const mounted = useMounted();
  const motionReady = useMotionReady();
  const stored = useSidebarStore((state) => state.isCollapsed);
  const chatExpanded = useSidebarStore((state) => state.chatNavigationExpanded);
  const automatic = responsive?.collapseNavigation ?? false;
  const preferRail = responsive?.preferNavigationRail ?? false;
  const collapsed = mounted && navigationCollapsed({ automatic, preferRail, stored, chatExpanded });
  const toggleCollapsed = useSidebarStore((state) => state.toggleCollapsed);
  const toggleChatNavigation = useSidebarStore((state) => state.toggleChatNavigation);
  useMenuSidebarToggle(automatic, preferRail);
  const phone = usePhoneLayout();
  if (phone) return null;
  const collapseControl = (
    <button
      type="button"
      onClick={
        automatic
          ? useSidebarStore.getState().open
          : preferRail
            ? toggleChatNavigation
            : toggleCollapsed
      }
      aria-label={collapsed ? t("expandSidebar") : t("collapseSidebar")}
      aria-expanded={!collapsed}
      title={collapsed ? t("expandSidebar") : t("collapseSidebar")}
      className="pressable-icon text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:ring-ring touch-hit flex h-9 w-9 shrink-0 items-center justify-center rounded-lg transition-colors outline-none focus-visible:ring-2"
    >
      {collapsed ? (
        <PanelLeftOpen className="h-[1.1rem] w-[1.1rem]" aria-hidden />
      ) : (
        <PanelLeftClose className="h-[1.1rem] w-[1.1rem]" aria-hidden />
      )}
    </button>
  );

  return (
    // `bg-sidebar`, a surface of its own, where this used to be `bg-card/55`
    // over a blur. Translucency put the column's apparent depth at the mercy of
    // whatever was behind it - it read as one shade over the page and another
    // over a card scrolled underneath - and the blur cost a compositor layer
    // the width of the window on every scroll. A token is one colour, it is the
    // navigation surface in both themes, and a deployment can
    // retheme it.
    <aside
      data-app-sidebar
      data-collapsed={collapsed ? "" : undefined}
      className={cn(
        "bg-sidebar hidden shrink-0 md:flex md:flex-col",
        motionReady && !automatic && "sidebar-width-motion",
        collapsed ? "w-14" : "w-[240px]",
      )}
    >
      {/* Native macOS window controls need their own draggable row, including
          when the navigation is collapsed. Hidden on every other surface. */}
      <div aria-hidden className="macos-window-controls" data-tauri-drag-region />
      {/* The brand heads the column because there is no top bar above `md` for
          it to head instead, and the collapse control sits beside it: the one
          control that is about the column rather than about anything in it,
          on the column's own title bar - where every editor and console with a
          collapsible panel puts one. Search shares this title bar; notifications stay by the account. */}
      {/* In the desktop app this row also drags the window. "deep", so its
          empty space drags and its controls still click -
          Tauri's drag script skips buttons and links on its own. */}
      <div
        data-titlebar
        data-tauri-drag-region="deep"
        className={cn(
          "flex shrink-0 items-center",
          collapsed ? "flex-col gap-1 px-2 py-2" : "h-14 gap-1 px-3",
        )}
      >
        {collapsed ? null : (
          <div className="min-w-0 flex-1">
            <BrandLink />
          </div>
        )}
        {collapsed ? (
          <>
            {collapseControl}
            <SidebarSearch />
          </>
        ) : (
          <>
            <SidebarSearch />
            {collapseControl}
          </>
        )}
      </div>
      <SidebarShell collapsed={collapsed}>
        <SidebarNav collapsed={collapsed} />
      </SidebarShell>
    </aside>
  );
}
