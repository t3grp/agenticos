import type { Overview, OverviewItem } from "@/lib/overview-api";
import { needsPerson } from "@/lib/overview-list";

/**
 * The Captain's crew tree: what needs the person, then what is moving, then
 * what is finished. An open chat that is not running sits with Working - it
 * is still in hand - and its own status badge says it is only a chat.
 */
export type CrewBucket = "needs" | "working" | "done";

export const CREW_BUCKETS: readonly CrewBucket[] = ["needs", "working", "done"];

export function crewBucket(item: OverviewItem): CrewBucket {
  if (needsPerson(item)) return "needs";
  return item.status === "done" ? "done" : "working";
}

export interface CrewSection {
  bucket: CrewBucket;
  items: OverviewItem[];
}

/** Crew in bucket order, most recently active first inside a bucket. */
export function crewSections(items: readonly OverviewItem[]): CrewSection[] {
  return CREW_BUCKETS.map((bucket) => ({
    bucket,
    items: items
      .filter((item) => crewBucket(item) === bucket)
      .toSorted((a, b) => b.active_at.localeCompare(a.active_at)),
  })).filter((section) => section.items.length > 0);
}

export interface CrewDigest {
  needs: number;
  working: number;
  done: number;
}

/** The counts the digest chips carry, from the same items the tree shows. */
export function crewDigest(overview: Overview): CrewDigest {
  const digest: CrewDigest = { needs: 0, working: 0, done: 0 };
  for (const item of overview.items) digest[crewBucket(item)] += 1;
  return digest;
}

/** The chats whose title, topic group or agent holds the words. */
export function crewMatches(overview: Overview, search: string): OverviewItem[] {
  const wanted = search.trim().toLocaleLowerCase();
  if (wanted === "") return overview.items;
  const names = new Map(overview.groups.map((group) => [group.id, group.name]));
  return overview.items.filter((item) => {
    const group = item.group_id === null ? "" : (names.get(item.group_id) ?? "");
    return [item.title ?? "", group, ...item.agents.map((agent) => agent.name)].some((text) =>
      text.toLocaleLowerCase().includes(wanted),
    );
  });
}
