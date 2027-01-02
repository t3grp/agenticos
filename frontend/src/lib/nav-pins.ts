import { NAV_GROUPS, navSectionFor, type NavGroup, type NavItem } from "@/lib/nav-sections";

/**
 * The sidebar a person sees: the items they pinned, the
 * page they are on when it is neither, and a More panel holding the rest.
 *
 * Pure functions over `NAV_GROUPS`, so the sidebar, its tests and the pin
 * toggles all answer the same questions. A pin is only an id: it never grants
 * access, so every id is resolved against the table and the caller's
 * `isVisible` (permissions plus the role's navigation choices) on each render.
 */

const LISTED_GROUPS: readonly NavGroup[] = NAV_GROUPS;

/** A stable id for an entry. The label key is what role navigation choices already store. */
export function navItemId(item: NavItem): string {
  return item.labelKey;
}

// Marks lists saved by the new client. Lists saved before the marker came from the old pin-to-show model, so they reset to showing every section.
// Each marker version records the entries that existed when it shipped: a list
// saved under an older marker gains entries added since, pinned by default, so
// a new destination is visible instead of buried in More. Unpinning saves under
// the current marker and stays unpinned.
const FORMAT_MARKER = "navPinsFormatV7";
const ENTRIES_ADDED_SINCE: Readonly<Record<string, readonly string[]>> = {
  navPinsFormatV2: ["marketplace", "today", "rooms", "overview", "captain"],
  navPinsFormatV3: ["today", "rooms", "overview", "captain"],
  navPinsFormatV4: ["rooms", "overview", "captain"],
  navPinsFormatV5: ["overview", "captain"],
  navPinsFormatV6: ["captain"],
};
export const defaultPinIds = (): string[] =>
  NAV_GROUPS.flatMap((group) => group.items.map(navItemId));
export function effectivePins(ids: readonly string[], hasPreferences?: boolean): string[] {
  if (hasPreferences === false) return defaultPinIds();
  if (ids.includes(FORMAT_MARKER)) return ids.filter((id) => id !== FORMAT_MARKER);
  for (const [marker, added] of Object.entries(ENTRIES_ADDED_SINCE)) {
    if (ids.includes(marker)) {
      const saved = ids.filter((id) => id !== marker);
      return [...saved, ...added.filter((id) => !saved.includes(id))];
    }
  }
  return defaultPinIds();
}
export function storedPins(ids: readonly string[]): string[] {
  return [FORMAT_MARKER, ...ids];
}

const PINNABLE: ReadonlyMap<string, NavItem> = new Map(
  LISTED_GROUPS.flatMap((group) => group.items.map((item) => [navItemId(item), item])),
);

/** Whether an id names a known entry that can be pinned. */
export function isPinnable(id: string): boolean {
  return PINNABLE.has(id);
}

export type MoreSection = {
  /** `null` for the admin entry, which closes the panel without a heading. */
  labelKey: string | null;
  items: NavItem[];
};

/** A visible sidebar section containing pins and, when needed, the current page. */
export type SidebarSection = MoreSection;

export type NavLayout = {
  fixed: NavItem[];
  pinned: NavItem[];
  /** The unpinned page being viewed, shown only while on it. */
  current: NavItem | null;
  /** Visible pinned/current items grouped in More-panel order. */
  sidebarSections: SidebarSection[];
  more: MoreSection[];
};

export function buildNavLayout({
  pinnedIds,
  pathname,
  isVisible,
  isAdmin,
}: {
  pinnedIds: readonly string[];
  pathname: string;
  isVisible: (item: NavItem) => boolean;
  isAdmin: boolean;
}): NavLayout {
  const fixed: NavItem[] = [];

  const visibleById = new Map<string, NavItem>();
  const visibleSections: MoreSection[] = [];
  for (const group of LISTED_GROUPS) {
    const items = group.adminOnly && !isAdmin ? [] : group.items.filter(isVisible);
    for (const item of items) visibleById.set(navItemId(item), item);
    if (items.length > 0) {
      visibleSections.push({ labelKey: group.adminOnly ? null : group.labelKey, items });
    }
  }

  const pinned: NavItem[] = [];
  for (const id of new Set(pinnedIds)) {
    const item = visibleById.get(id);
    if (item) pinned.push(item);
  }

  const here = navSectionFor(pathname)?.item;
  const current = here && visibleById.has(navItemId(here)) && !pinned.includes(here) ? here : null;

  const sidebarSections = visibleSections.flatMap(({ labelKey, items: visibleItems }) => {
    const sectionIds = new Set(visibleItems.map(navItemId));
    const items = pinned.filter((item) => sectionIds.has(navItemId(item)));
    if (current && sectionIds.has(navItemId(current))) items.push(current);
    return items.length > 0 ? [{ labelKey, items }] : [];
  });

  return { fixed, pinned, current, sidebarSections, more: visibleSections };
}

/**
 * The ids to store after toggling `id`: the saved ids minus any this build no
 * longer knows, with `id` removed when pinned and appended when not.
 */
export function toggledPins(saved: readonly string[], id: string): string[] {
  const kept = saved.filter((saved_id) => isPinnable(saved_id) && saved_id !== id);
  return saved.includes(id) ? kept : [...kept, id];
}
