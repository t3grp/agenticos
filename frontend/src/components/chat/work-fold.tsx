"use client";

import { useEffect, useId, useState, type ReactNode } from "react";
import {
  ChevronRight,
  CircleAlert,
  Check,
  MessageCircleQuestion,
  OctagonPause,
  ShieldCheck,
  X,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { ThinkingOrb } from "@/components/ui/thinking-orb";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { usePhoneLayout } from "@/hooks/use-phone-layout";
import { DisclosureContent } from "@/components/ui/disclosure-content";
import { formatElapsed } from "@/lib/elapsed";
import { cn } from "@/lib/utils";
import { useMainChat } from "./main-chat-context";

/**
 * How long this turn has been working, ticking while it streams and frozen after.
 *
 * Null for a turn that was never watched live - a reloaded one - which has to take
 * its duration from the run instead. Measured from the turn's own timestamp, so a
 * page opened mid-turn counts from when the turn began rather than from now.
 */
export function useTurnElapsed(startedAt: Date | undefined, running: boolean): number | null {
  const [elapsed, setElapsed] = useState<number | null>(null);
  // The start as a number: a streamed turn's message is rebuilt on every delta,
  // and keyed on the `Date` itself the interval was torn down and set up again
  // with each one.
  const start = startedAt?.getTime();
  useEffect(() => {
    if (!running || start === undefined) return;
    const tick = () => setElapsed(Date.now() - start);
    // The label only shows whole seconds; rebuilding a long activity timeline
    // four times a second adds renders without conveying more progress.
    const id = window.setInterval(tick, 1000);
    return () => {
      window.clearInterval(id);
      // The last reading stands as the turn's duration once it stops.
      tick();
    };
  }, [running, start]);
  return elapsed;
}

/**
 * How long a running turn may go without its process stamping itself alive
 * before the fold says so. A live run beats every 15 seconds, and the
 * conversation listing re-reads every 30 seconds while the live-update
 * socket is up (4 seconds while it is down), so a healthy run's last beat
 * can read up to ~45 seconds old through this channel; 90 seconds is past
 * that noise and still 30 seconds before the stale-run sweep ends the run
 * at 120. A hung model call keeps beating, so this does not catch a hang -
 * the per-request timeout ends that instead. What it catches is a process
 * that has gone quiet.
 */
export const STALLED_AFTER_MS = 90_000;

/**
 * The turn's one live line before anything has arrived: what it is doing, in
 * plain words, with the seconds beside it - the line `WorkFold` keeps once the
 * first step or thought comes in, so the turn opens on the same line it runs on.
 * A run whose process has gone quiet says so instead of "starting".
 */
export function StartingLine({
  elapsedMs,
  stalledFor,
}: {
  elapsedMs: number | null;
  stalledFor?: string | null;
}) {
  const t = useTranslations("chat.steps");
  return (
    <p role="status" className="flex min-h-8 items-center gap-2 px-2 py-1 text-[13px]">
      <span className="flex size-5 shrink-0 items-center justify-center" aria-hidden>
        <ThinkingOrb state="breathing" size={20} className="size-5 opacity-80" />
      </span>
      <span className="shimmer-text text-foreground/85 font-medium">
        {stalledFor ? t("stalledFor", { duration: stalledFor }) : t("starting")}
      </span>
      {elapsedMs !== null && (
        <>
          {" "}
          <span className="text-muted-foreground ml-auto shrink-0 pl-2 text-xs tabular-nums">
            {formatElapsed(elapsedMs, t)}
          </span>
        </>
      )}
    </p>
  );
}

/**
 * What a model's reasoning says it is doing now: the last heading it wrote, as
 * the models that expose their reasoning head each block -
 * `**Analyzing attached files**`. Null when it wrote none.
 */
export function reasoningHeadline(text: string | undefined): string | null {
  if (!text) return null;
  const headings = [...text.matchAll(/\*\*([^*\n]{3,80})\*\*/g)];
  return headings.at(-1)?.[1]?.trim() ?? null;
}

/**
 * The work before an answer, as one line.
 *
 * While it runs, the line is the step happening now, in plain words, with the
 * seconds beside it: "Writing bill-splitter.html · 12s". It swaps at each step
 * rather than growing a list. Once it ends, the line says what came of it -
 * "Published Bill splitter in 35s · 4 steps" - or, for work that left nothing
 * behind, how long it took: "Worked for 12s · 3 steps". Either opens onto the
 * steps it replaced.
 */
export function WorkFold({
  steps,
  current,
  durationMs,
  stopped = false,
  failed = false,
  running = false,
  waiting,
  children,
  activity,
  lastHeartbeatAt,
  outcome,
}: {
  /** Tool calls folded away; none means the turn only thought. */
  steps: number;
  /** Keep the newest update visible while its tools are running. */
  current?: ReactNode;
  durationMs: number | null;
  /** The run was stopped, which the line says instead of "Worked". */
  stopped?: boolean;
  failed?: boolean;
  running?: boolean;
  waiting?: "awaiting_answer" | "awaiting_approval";
  children: ReactNode;
  /** A short live action label, never a streaming thought or a nested tool card. */
  activity?: string;
  /** When the run behind this turn last stamped itself alive, if known. */
  lastHeartbeatAt?: Date;
  /** What the finished work left behind, from `workOutcome`; leads the line when set. */
  outcome?: string | null;
}) {
  const t = useTranslations("chat.steps");
  const tChat = useTranslations("chat");
  const tCommon = useTranslations("common");
  // Status changes preserve the disclosure and the reader's explicit choice.
  // Neither streaming nor replay auto-expands diagnostic output.
  const [open, setOpen] = useState(false);
  // A phone opens the steps in a sheet over the conversation, as a phone's own
  // chat apps do, rather than a short scrolling box inside the transcript.
  const phone = usePhoneLayout();
  const mainChat = useMainChat();
  const historyId = useId();
  const toggleId = useId();
  const duration = durationMs === null ? null : formatElapsed(durationMs, t);
  const runText = useTranslations("pages.runs");
  // Stalled is a sub-state of running, not a terminal one: the run is still
  // going as far as the console knows, but its process has gone quiet. The
  // age is read off the same one-second tick as the turn's own elapsed time,
  // so the label stays current without reading the clock during render.
  // When the turn stops, the last reading stands - but the guard below
  // keeps it from ever calling a finished turn stalled.
  const heartbeatAgeMs = useTurnElapsed(lastHeartbeatAt, running);
  const stalledMs = running ? heartbeatAgeMs : null;
  const stalledFor =
    stalledMs !== null && stalledMs > STALLED_AFTER_MS ? formatElapsed(stalledMs, t) : null;
  const result = !failed && !waiting && !running && !stopped && steps > 0 ? outcome : null;
  const label = failed
    ? duration === null
      ? t("failedWork", { count: steps })
      : t("failedAfter", { duration, count: steps })
    : waiting
      ? runText("toolState", { status: waiting })
      : stalledFor !== null
        ? t("stalledFor", { duration: stalledFor })
        : running
          ? (activity ?? t("working"))
          : result
            ? duration === null
              ? result
              : t("outcomeIn", { outcome: result, duration })
            : stopped
              ? duration === null
                ? t("stopped", { count: steps })
                : t("stoppedAfter", { duration, count: steps })
              : steps === 0
                ? duration === null
                  ? tChat("thoughtAboutIt")
                  : t("thoughtFor", { duration })
                : duration === null
                  ? t("worked", { count: steps })
                  : t("workedFor", { duration, count: steps });

  return (
    <div>
      <button
        type="button"
        id={toggleId}
        data-message-disclosure
        aria-controls={open && !phone ? historyId : undefined}
        aria-expanded={open}
        aria-haspopup={phone ? "dialog" : undefined}
        onClick={() => setOpen(!open)}
        className="group text-muted-foreground hover:text-foreground hover:bg-muted/60 focus-visible:ring-ring flex min-h-8 w-full min-w-0 items-center gap-2 rounded-lg px-2 py-1 text-left text-[13px] transition-colors focus-visible:ring-2 focus-visible:outline-none motion-reduce:transition-none"
      >
        <span className="flex size-5 shrink-0 items-center justify-center" aria-hidden>
          {failed ? (
            <CircleAlert className="text-destructive size-3.5" />
          ) : waiting === "awaiting_approval" ? (
            <ShieldCheck className="text-foreground/75 size-3.5" />
          ) : waiting === "awaiting_answer" ? (
            <MessageCircleQuestion className="size-3.5" />
          ) : stopped ? (
            <OctagonPause className="size-3.5" />
          ) : running ? (
            <ThinkingOrb state="breathing" size={20} className="size-5 opacity-80" />
          ) : (
            <Check className="size-3.5" />
          )}
        </span>
        <span
          title={label}
          className={cn(
            // A long App title truncates rather than pushing the chevron off a phone.
            "min-w-0 truncate leading-5 whitespace-nowrap",
            running ? "shimmer-text font-medium" : "tabular-nums",
            (running || waiting) && "text-foreground/85",
          )}
        >
          {label}
          {result && (
            <>
              {" "}
              <span className="text-xs">{t("outcomeSteps", { count: steps })}</span>
            </>
          )}
        </span>
        <ChevronRight
          aria-hidden
          className={cn(
            "size-3.5 shrink-0 opacity-50 transition-transform motion-reduce:transition-none",
            open && !phone && "rotate-90",
          )}
        />
        {running && duration !== null && (
          // The space keeps the step and its seconds apart for a screen reader.
          <>
            {" "}
            <span className="text-muted-foreground ml-auto shrink-0 pl-2 text-xs tabular-nums">
              {duration}
            </span>
          </>
        )}
      </button>
      {!open && current}
      {phone ? (
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetContent
            side="bottom"
            className={cn(
              "bg-background max-h-[85dvh] rounded-t-3xl",
              mainChat && "chat-agent-steps-sheet",
            )}
          >
            <SheetHeader className="relative min-h-16 flex-row items-center border-0 pt-4 pr-4 pl-18">
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label={tCommon("close")}
                className="bg-card absolute top-3 left-4 inline-flex size-11 items-center justify-center rounded-full shadow-sm"
              >
                <X className="size-5" aria-hidden />
              </button>
              <SheetTitle className="text-base font-semibold">{label}</SheetTitle>
            </SheetHeader>
            <div
              data-chat-work-steps
              data-work-timeline
              // The steps draw their own rail between their icons; a second line
              // down the sheet's edge read as a border around nothing.
              className="relative min-h-0 space-y-1.5 overflow-y-auto overscroll-contain px-4 pb-[calc(1rem+var(--safe-bottom,0px))]"
            >
              {children}
            </div>
          </SheetContent>
        </Sheet>
      ) : (
        <DisclosureContent open={open} triggerId={toggleId}>
          <div
            id={historyId}
            role="region"
            aria-labelledby={toggleId}
            // Focus lets keyboard users scroll to steps outside the visible region.
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
            tabIndex={0}
            className={cn(
              "focus-visible:ring-ring mt-2 rounded-lg p-1 focus-visible:ring-2 focus-visible:outline-none focus-visible:ring-inset",
              "max-h-[min(24rem,50dvh)] scrollbar-thin overflow-y-auto overscroll-contain",
            )}
          >
            <div data-chat-work-steps className="space-y-1.5">
              {children}
            </div>
          </div>
        </DisclosureContent>
      )}
    </div>
  );
}
