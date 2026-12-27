import type { Overview, OverviewItem, OverviewStatus } from "@/lib/overview-api";

/** What needs the person first, then what moves, then what is finished. */
export const OVERVIEW_STATUSES: readonly OverviewStatus[] = [
  "needs_you",
  "stopped",
  "working",
  "open",
  "done",
];

export type OverviewGrouping = "topic" | "status" | "agent";

export interface OverviewSection {
  key: string;
  /** A name somebody or something gave it; null for one the page names itself. */
  name: string | null;
  reason: string | null;
  status: OverviewStatus | null;
  items: OverviewItem[];
}

/** Whether a chat waits on the person: a decision, an answer, or a task that stopped. */
export function needsPerson(item: OverviewItem): boolean {
  return item.status === "needs_you" || item.status === "stopped";
}

function byUrgency(a: OverviewItem, b: OverviewItem): number {
  return (
    OVERVIEW_STATUSES.indexOf(a.status) - OVERVIEW_STATUSES.indexOf(b.status) ||
    b.active_at.localeCompare(a.active_at)
  );
}

/** The chats whose title, group or agent holds the words, with the status asked for. */
export function overviewMatches(
  overview: Overview,
  { search, status }: { search: string; status: OverviewStatus | "all" },
): OverviewItem[] {
  const wanted = search.trim().toLocaleLowerCase();
  const names = new Map(overview.groups.map((group) => [group.id, group.name]));
  return overview.items.filter((item) => {
    if (status !== "all" && item.status !== status) return false;
    if (wanted === "") return true;
    const group = item.group_id === null ? "" : (names.get(item.group_id) ?? "");
    return [item.title ?? "", group, ...item.agents.map((agent) => agent.name)].some((text) =>
      text.toLocaleLowerCase().includes(wanted),
    );
  });
}

/**
 * The list in sections, those with something waiting first and otherwise the most
 * recently active first. Chats without a group come last, whatever they hold: they
 * are the page's remainder, not a topic.
 */
export function overviewSections(
  overview: Overview,
  items: readonly OverviewItem[],
  grouping: OverviewGrouping,
): OverviewSection[] {
  const groups = new Map(overview.groups.map((group) => [group.id, group]));
  const sections = new Map<string, OverviewSection>();
  for (const item of items) {
    const group = item.group_id === null ? undefined : groups.get(item.group_id);
    const agent = item.agents[0];
    const section: Omit<OverviewSection, "items"> =
      grouping === "status"
        ? { key: item.status, name: null, reason: null, status: item.status }
        : grouping === "agent"
          ? { key: agent?.id ?? "none", name: agent?.name ?? null, reason: null, status: null }
          : {
              key: group?.id ?? "none",
              name: group?.name ?? null,
              reason: group?.reason ?? null,
              status: null,
            };
    const held = sections.get(section.key);
    if (held) held.items.push(item);
    else sections.set(section.key, { ...section, items: [item] });
  }
  const latest = (section: OverviewSection) =>
    section.items.reduce((max, item) => (item.active_at > max ? item.active_at : max), "");
  return [...sections.values()]
    .map((section) => ({ ...section, items: section.items.toSorted(byUrgency) }))
    .toSorted((a, b) => {
      if (grouping === "status")
        return OVERVIEW_STATUSES.indexOf(a.status!) - OVERVIEW_STATUSES.indexOf(b.status!);
      return (
        Number(a.key === "none") - Number(b.key === "none") ||
        Number(b.items.some(needsPerson)) - Number(a.items.some(needsPerson)) ||
        latest(b).localeCompare(latest(a))
      );
    });
}

/** The chat a console link opens - `/chat?id=...` - or null for any other link. */
export function linkedChat(href: string | null, origin: string): string | null {
  if (href === null || !href.startsWith("/chat?")) return null;
  const params = new URL(href, origin).searchParams;
  return params.get("id");
}
