"use client";

import { useEffect, useMemo, useState } from "react";
import { CalendarClock, Search } from "lucide-react";
import { useFormatter, useTranslations } from "next-intl";
import { toast } from "sonner";

import { ErrorState, LoadingState } from "@/components/states";
import {
  Badge,
  Button,
  Checkbox,
  ListCard,
  ListCardEmpty,
  Pager,
  SearchInput,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui";
import { useDebounced } from "@/components/ui/list-controls";
import { useRoutineFleet } from "@/hooks/use-routine-fleet";
import { getErrorMessage } from "@/lib/api-error";
import {
  FLEET_BULK_MAX,
  FLEET_PAGE_SIZE,
  fleetAttentionCount,
  fleetHealthVariant,
  type FleetBulkAction,
  type FleetHealth,
  type FleetSort,
  type RoutineFleetBulkResult,
  type RoutineFleetItem,
} from "@/lib/routine-fleet-api";
import { cadenceText } from "@/lib/trigger-format";
import { cn } from "@/lib/utils";

const HEALTHS: FleetHealth[] = [
  "failing",
  "auto_stopped",
  "setup_required",
  "budget_paused",
  "overdue",
  "never_run",
  "stale",
  "paused",
  "active",
];

const RUN_STATUSES = new Set([
  "completed",
  "failed",
  "budget_exceeded",
  "running",
  "pending",
  "cancelled",
  "awaiting_approval",
  "awaiting_answer",
  "guardrail_blocked",
  "loop_stopped",
]);

const REFUSALS = new Set(["not_manageable", "setup_required", "invalid_agent"]);

/**
 * Variant A of the routine fleet admin (Sherman's pick, 2 Jan 2027): a
 * summary strip over the whole visible fleet, then the server-filtered
 * table — search, health filter, attention/cost/next-fire sort, paging —
 * with selection and a bulk pause/resume bar reporting each routine's
 * changed/unchanged/refused outcome. On a phone the table becomes cards;
 * the strip, toolbar and bulk bar stay.
 */
export function RoutineFleet() {
  const t = useTranslations("triggers");
  const tf = useTranslations("triggers.fleet");
  const tErrors = useTranslations("errors");
  const tc = useTranslations("common");
  const format = useFormatter();
  // Relative times read against a minute-ticking clock, passed explicitly so
  // next-intl needs no global `now` configured.
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 60_000);
    return () => clearInterval(timer);
  }, []);
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebounced(search);
  const [health, setHealth] = useState<FleetHealth | null>(null);
  const [sort, setSort] = useState<FleetSort>("attention");
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [result, setResult] = useState<RoutineFleetBulkResult | null>(null);
  const fleet = useRoutineFleet({
    search: debouncedSearch,
    health,
    sort,
    skip: page * FLEET_PAGE_SIZE,
    limit: FLEET_PAGE_SIZE,
  });
  const data = fleet.data;
  const items = useMemo(() => data?.items ?? [], [data]);
  const days = data?.window_days ?? 30;
  const pageCount = Math.max(1, Math.ceil((data?.total ?? 0) / FLEET_PAGE_SIZE));
  const manageable = items.filter((item) => item.can_manage);
  const allSelected =
    manageable.length > 0 && manageable.every((item) => selected.has(item.trigger_id));
  const someSelected = manageable.some((item) => selected.has(item.trigger_id));
  const filtered = debouncedSearch.trim() !== "" || health !== null;

  const resetPage = () => setPage(0);
  // Selection is capped at the bulk endpoint's ceiling, enforced where the
  // operator selects — never by silently slicing at submit time, which
  // would drop routines the count said were included.
  const atLimit = selected.size >= FLEET_BULK_MAX;
  const hiddenSelected = [...selected].filter(
    (id) => !items.some((item) => item.trigger_id === id),
  ).length;
  const toggle = (id: string, on: boolean) =>
    setSelected((current) => {
      const next = new Set(current);
      // An unselected row's checkbox is disabled at the cap, so `on` here
      // is always within it; toggleAll enforces the same cap in bulk.
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const toggleAll = (on: boolean) =>
    setSelected((current) => {
      const next = new Set(current);
      for (const item of manageable) {
        if (on) {
          if (next.size >= FLEET_BULK_MAX) break;
          next.add(item.trigger_id);
        } else next.delete(item.trigger_id);
      }
      return next;
    });

  const act = async (action: FleetBulkAction) => {
    const submitted = [...selected];
    try {
      const outcome = await fleet.bulk.mutateAsync({ action, triggerIds: submitted });
      setResult(outcome);
      // Selection is locked while the call is in flight, so the submitted
      // snapshot is the whole selection; refused routines stay selected.
      setSelected(
        new Set(
          outcome.items.filter((item) => item.outcome === "refused").map((i) => i.trigger_id),
        ),
      );
    } catch (error) {
      toast.error(getErrorMessage(error, tErrors));
    }
  };

  const money = (value: number | string) =>
    format.number(Number(value), { style: "currency", currency: "USD" });
  const when = (value: string | null) =>
    value === null ? tf("none") : format.relativeTime(new Date(value), now);
  const nameOf = (item: RoutineFleetItem) => item.name ?? item.agent_name;

  const lastRun = (item: RoutineFleetItem) => {
    if (item.last_run_at === null && item.last_fired_at === null) return tf("never");
    const at = item.last_run_at ?? item.last_fired_at;
    if (item.last_run_status === null || at === null) return when(at);
    const status = RUN_STATUSES.has(item.last_run_status)
      ? t(`fireStatus.${item.last_run_status}` as never)
      : item.last_run_status;
    return tf("lastRun", { status, when: format.relativeTime(new Date(at), now) });
  };

  const failures = (item: RoutineFleetItem) => {
    const parts: string[] = [];
    if (item.consecutive_failures > 0 || item.failed_runs_window > 0) {
      parts.push(
        item.max_failures === null
          ? tf("failures", {
              consecutive: item.consecutive_failures,
              failed: item.failed_runs_window,
              days,
            })
          : tf("failuresLimit", {
              consecutive: item.consecutive_failures,
              limit: item.max_failures,
              failed: item.failed_runs_window,
              days,
            }),
      );
    }
    if (item.blocked_attempts_window > 0) {
      parts.push(tf("blocked", { count: item.blocked_attempts_window, days }));
    }
    return parts.length > 0 ? parts.join(" · ") : "0";
  };

  const cost = (item: RoutineFleetItem) => (
    <>
      <div>{money(item.cost_window_usd)}</div>
      {item.monthly_budget_usd !== null && (
        <div className="text-muted-foreground text-xs">
          {tf("monthSpend", {
            spent: money(item.spent_this_month),
            budget: money(item.monthly_budget_usd),
          })}
        </div>
      )}
    </>
  );

  const checkbox = (item: RoutineFleetItem) => (
    <Checkbox
      checked={selected.has(item.trigger_id)}
      disabled={
        !item.can_manage || fleet.bulk.isPending || (atLimit && !selected.has(item.trigger_id))
      }
      onCheckedChange={(checked) => toggle(item.trigger_id, checked === true)}
      aria-label={tf("selectOne", { name: nameOf(item) })}
    />
  );

  const chip = (item: RoutineFleetItem) => (
    <Badge variant={fleetHealthVariant(item.health)}>{tf(`health.${item.health}`)}</Badge>
  );

  const summary = data?.summary;
  const stats: [string, string][] = summary
    ? [
        [format.number(summary.total), tf("statRoutines")],
        [format.number(summary.active), tf("statActive")],
        [format.number(fleetAttentionCount(summary)), tf("statAttention")],
        [format.number(summary.never_run), tf("statNeverRun")],
        [format.number(summary.stale), tf("statStale")],
        [money(summary.cost_window_usd), tf("statCost", { days })],
      ]
    : [];

  const refusedNames = result
    ? result.items
        .filter((item) => item.outcome === "refused")
        .map((item) => {
          const row = items.find((candidate) => candidate.trigger_id === item.trigger_id);
          const reason =
            item.reason !== null && REFUSALS.has(item.reason)
              ? tf(`refusal.${item.reason}` as never)
              : tf("refusal.other");
          return tf("bulkRefused", { name: row ? nameOf(row) : item.trigger_id, reason });
        })
    : [];

  return (
    <ListCard title={tf("title")} contentClassName="space-y-3">
      {fleet.isError ? (
        <ErrorState
          title={tf("loadError")}
          description={getErrorMessage(fleet.error, tErrors)}
          cta={{ label: tc("retry"), onClick: () => void fleet.refetch() }}
        />
      ) : fleet.isLoading || !data ? (
        <LoadingState variant="skeleton-list" rows={4} />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
            {stats.map(([value, label]) => (
              <div key={label} className="border-border bg-card rounded-xl border p-3">
                <div className="text-xl font-semibold">{value}</div>
                <div className="text-muted-foreground text-xs">{label}</div>
              </div>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <SearchInput
              value={search}
              onChange={(value) => {
                setSearch(value);
                resetPage();
              }}
              placeholder={tf("searchPlaceholder")}
              maxLength={200}
              className="min-w-0 flex-1 sm:flex-none"
            />
            <Select
              value={health ?? "all"}
              onValueChange={(value) => {
                setHealth(value === "all" ? null : (value as FleetHealth));
                resetPage();
              }}
            >
              <SelectTrigger size="sm" className="w-44" aria-label={tf("healthLabel")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{tf("healthAll")}</SelectItem>
                {HEALTHS.map((value) => (
                  <SelectItem key={value} value={value}>
                    {tf(`health.${value}`)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select
              value={sort}
              onValueChange={(value) => {
                setSort(value as FleetSort);
                resetPage();
              }}
            >
              <SelectTrigger size="sm" className="w-44" aria-label={tf("sortLabel")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="attention">{tf("sortAttention")}</SelectItem>
                <SelectItem value="cost">{tf("sortCost", { days })}</SelectItem>
                <SelectItem value="next_fire">{tf("sortNext")}</SelectItem>
              </SelectContent>
            </Select>
          </div>

          {selected.size > 0 && (
            <div className="border-border bg-card flex flex-wrap items-center gap-2 rounded-xl border p-2">
              <span className="text-sm font-medium">
                {tf("selected", { count: selected.size })}
                {hiddenSelected > 0 && (
                  <span className="text-muted-foreground font-normal">
                    {" "}
                    {tf("selectedHidden", { count: hiddenSelected })}
                  </span>
                )}
                {atLimit && (
                  <span className="text-muted-foreground font-normal">
                    {" "}
                    {tf("selectionLimit", { limit: FLEET_BULK_MAX })}
                  </span>
                )}
              </span>
              <Button
                size="sm"
                disabled={fleet.bulk.isPending || fleet.isPlaceholderData}
                onClick={() => void act("pause")}
              >
                {tf("pauseSelected")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={fleet.bulk.isPending || fleet.isPlaceholderData}
                onClick={() => void act("resume")}
              >
                {tf("resumeSelected")}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={fleet.bulk.isPending}
                onClick={() => setSelected(new Set())}
              >
                {tf("clearSelection")}
              </Button>
            </div>
          )}

          {result && (
            <div role="status" className="text-sm">
              <span className="font-medium">
                {tf("bulkResult", {
                  changed: result.changed,
                  unchanged: result.unchanged,
                  refused: result.refused,
                })}
              </span>
              {refusedNames.length > 0 && (
                <span className="text-muted-foreground"> · {refusedNames.join(" · ")}</span>
              )}
            </div>
          )}

          {items.length === 0 ? (
            <ListCardEmpty
              icon={filtered ? Search : CalendarClock}
              title={filtered ? tf("noMatchesTitle") : tf("emptyTitle")}
              onClearFilters={
                filtered
                  ? () => {
                      setSearch("");
                      setHealth(null);
                      resetPage();
                    }
                  : undefined
              }
            />
          ) : (
            <>
              <div className="border-border hidden overflow-x-auto rounded-xl border md:block">
                <table className="w-full border-collapse text-sm">
                  <thead>
                    <tr className="border-border border-b text-left">
                      <th scope="col" className="p-3">
                        <Checkbox
                          checked={allSelected ? true : someSelected ? "indeterminate" : false}
                          disabled={fleet.bulk.isPending}
                          onCheckedChange={(checked) => toggleAll(checked === true)}
                          aria-label={tf("selectAll")}
                        />
                      </th>
                      {(
                        [
                          tf("columnRoutine"),
                          tf("columnState"),
                          tf("columnSchedule"),
                          tf("columnLastRun"),
                          tf("columnNextFire"),
                          tf("columnFailures"),
                          tf("columnCost", { days }),
                        ] as const
                      ).map((heading) => (
                        <th
                          key={heading}
                          scope="col"
                          className="text-muted-foreground p-3 text-xs font-medium tracking-wide uppercase"
                        >
                          {heading}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((item) => (
                      <tr
                        key={item.trigger_id}
                        className={cn(
                          "border-border border-b align-top last:border-b-0",
                          selected.has(item.trigger_id) && "bg-primary/5",
                        )}
                      >
                        <td className="p-3">{checkbox(item)}</td>
                        <td className="p-3">
                          <div className="font-medium">{nameOf(item)}</div>
                          <div className="text-muted-foreground text-xs">{item.agent_name}</div>
                        </td>
                        <td className="p-3">{chip(item)}</td>
                        <td className="p-3">{cadenceText(item, t)}</td>
                        <td className="p-3">{lastRun(item)}</td>
                        <td className="p-3">{when(item.next_fire_at)}</td>
                        <td className="p-3">{failures(item)}</td>
                        <td className="p-3">{cost(item)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* Cards, not list items: the routines list below owns the
                  page's listitems, and a second set with the same names
                  makes every name-based lookup ambiguous. */}
              <div className="space-y-2 md:hidden">
                {items.map((item) => (
                  <div
                    key={item.trigger_id}
                    className={cn(
                      "border-border bg-card rounded-xl border p-3",
                      selected.has(item.trigger_id) && "bg-primary/5",
                    )}
                  >
                    <div className="flex items-start gap-2">
                      {checkbox(item)}
                      <div className="min-w-0 flex-1">
                        <div className="font-medium">{nameOf(item)}</div>
                        <div className="text-muted-foreground text-xs">{item.agent_name}</div>
                      </div>
                      {chip(item)}
                    </div>
                    <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
                      <div>
                        <dt className="text-muted-foreground text-xs">{tf("columnSchedule")}</dt>
                        <dd>{cadenceText(item, t)}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground text-xs">{tf("columnNextFire")}</dt>
                        <dd>{when(item.next_fire_at)}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground text-xs">{tf("columnLastRun")}</dt>
                        <dd>{lastRun(item)}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground text-xs">{tf("columnFailures")}</dt>
                        <dd>{failures(item)}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground text-xs">
                          {tf("columnCost", { days })}
                        </dt>
                        <dd>{cost(item)}</dd>
                      </div>
                    </dl>
                  </div>
                ))}
              </div>

              <Pager
                page={page}
                pageCount={pageCount}
                matched={data.total}
                total={data.total}
                onPage={setPage}
                counted={t("routineCount", { count: data.total })}
                isLoading={fleet.isFetching}
              />
            </>
          )}
        </>
      )}
    </ListCard>
  );
}
