import {
  AtSign,
  Bell,
  CalendarClock,
  ClipboardCheck,
  CircleDollarSign,
  FileCheck2,
  FileText,
  FileX2,
  Flag,
  GitPullRequest,
  Hand,
  Lightbulb,
  Link2,
  ListChecks,
  MailPlus,
  Megaphone,
  MessageCircle,
  PieChart,
  Radar,
  ServerCog,
  ServerCrash,
  Share2,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  UserRoundCog,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { WorkflowIcon as Workflow } from "@/components/icons/product-icons";
import type { NotificationChannel } from "@/lib/notification-preferences-api";

interface PreferenceEvent {
  /** The backend's own `NotificationEventType` value. */
  eventType: string;
  /** Catalog key: the name, plus `Trigger` - the same suffix `OPTIONAL_EMAILS`
   * uses, so the three events that reuse those keys need no key of their own. */
  words: string;
  icon: LucideIcon;
}

export const CHANNEL_LABEL: Record<NotificationChannel, string> = {
  in_app: "inAppChannel",
  email: "emailChannel",
  push: "pushChannel",
  slack: "slackChannel",
  telegram: "telegramChannel",
  mattermost: "mattermostChannel",
  teams: "teamsChannel",
  sms: "smsChannel",
  imessage: "imessageChannel",
  discord: "discordChannel",
};

export const PREFERENCE_EVENTS: readonly PreferenceEvent[] = [
  {
    eventType: "run_completed",
    words: "prefRunCompleted",
    icon: Bell,
  },
  {
    eventType: "run_failed",
    words: "prefRunFailed",
    icon: XCircle,
  },
  {
    eventType: "artifact_version_published",
    words: "prefArtifactVersionPublished",
    icon: FileText,
  },
  {
    eventType: "resource_shared",
    words: "prefResourceShared",
    icon: Share2,
  },
  {
    eventType: "mentioned",
    words: "prefMentioned",
    icon: AtSign,
  },
  {
    eventType: "invitation_received",
    words: "prefInvitationReceived",
    icon: MailPlus,
  },
  {
    eventType: "room_mention",
    words: "prefRoomMention",
    icon: AtSign,
  },
  {
    eventType: "room_thread_reply",
    words: "prefRoomThreadReply",
    icon: MessageCircle,
  },
  {
    eventType: "budget_warning",
    words: "prefBudgetWarning",
    icon: CircleDollarSign,
  },
  {
    eventType: "mcp_server_down",
    words: "prefMcpServerDown",
    icon: ServerCrash,
  },
  {
    eventType: "mcp_server_recovered",
    words: "prefMcpServerRecovered",
    icon: ServerCog,
  },
  {
    eventType: "eval_run_finished",
    words: "prefEvalRunFinished",
    icon: ListChecks,
  },
  {
    eventType: "case_generation_finished",
    words: "prefCaseGenerationFinished",
    icon: Sparkles,
  },
  {
    eventType: "improvement_finished",
    words: "prefImprovementFinished",
    icon: Sparkles,
  },
  {
    eventType: "eval_suite_reevaluated",
    words: "prefSuiteReevaluated",
    icon: ListChecks,
  },
  {
    eventType: "eval_suite_failed",
    words: "prefEvalSuiteFailed",
    icon: ListChecks,
  },
  {
    eventType: "promotion_overridden",
    words: "prefPromotionOverridden",
    icon: ShieldAlert,
  },
  {
    eventType: "shared_change_applied",
    words: "prefSharedChangeApplied",
    icon: GitPullRequest,
  },
  {
    eventType: "ingestion_completed",
    words: "prefIngestionCompleted",
    icon: FileCheck2,
  },
  {
    eventType: "ingestion_failed",
    words: "prefIngestionFailed",
    icon: FileX2,
  },
  // The first three reuse `OPTIONAL_EMAILS`' own catalog keys: same event, same
  // name and trigger sentence, just this event's other channels rather
  // than its email one - `notify_budget_alerts` and friends above already
  // cover email, and `GET /notifications/preferences` never offers it again.
  {
    eventType: "budget_exceeded",
    words: "optionalBudget",
    icon: CircleDollarSign,
  },
  {
    eventType: "approval_requested",
    words: "optionalApprovals",
    icon: Hand,
  },
  {
    eventType: "approval_expired",
    words: "optionalApprovalExpired",
    icon: Hand,
  },
  {
    eventType: "usage_report",
    words: "optionalUsage",
    icon: PieChart,
  },
  {
    eventType: "agent_usage_report",
    words: "prefAgentUsageReport",
    icon: PieChart,
  },
  {
    eventType: "suggestion",
    words: "prefSuggestion",
    icon: Lightbulb,
  },
  {
    eventType: "finding",
    words: "prefFinding",
    icon: Radar,
  },
  {
    eventType: "capability_requested",
    words: "prefCapabilityRequested",
    icon: Sparkles,
  },
  {
    eventType: "announcement",
    words: "prefAnnouncement",
    icon: Megaphone,
  },
  {
    eventType: "workflow_input_requested",
    words: "prefWorkflowInputRequested",
    icon: ShieldCheck,
  },
  {
    eventType: "workflow_notification",
    words: "prefWorkflowNotification",
    icon: Workflow,
  },
  {
    eventType: "memory_deadline_change",
    words: "prefMemoryDeadlineChange",
    icon: CalendarClock,
  },
  {
    eventType: "workflow_log_alert",
    words: "prefWorkflowLogAlert",
    icon: Bell,
  },
  {
    eventType: "artifact_owner_changed",
    words: "prefArtifactOwnerChanged",
    icon: UserRoundCog,
  },
  {
    eventType: "artifact_share_requested",
    words: "prefArtifactShareRequested",
    icon: GitPullRequest,
  },
  {
    eventType: "channel_binding_requested",
    words: "prefChannelBindingRequested",
    icon: Link2,
  },
  {
    eventType: "channel_binding_decided",
    words: "prefChannelBindingDecided",
    icon: Link2,
  },
  {
    eventType: "content_reported",
    words: "prefContentReported",
    icon: Flag,
  },
  {
    eventType: "table_cells_review",
    words: "prefTableCellsReview",
    icon: ClipboardCheck,
  },
];

/**
 * Events whose e-mail is still a legacy `notify_*` column, set in the card above
 * rather than here. Mirrors the backend's `LEGACY_EMAIL_COLUMN`.
 */
export const LEGACY_EMAIL_EVENTS: ReadonlySet<string> = new Set([
  "budget_exceeded",
  "approval_requested",
  "usage_report",
  "agent_usage_report",
]);

/**
 * Events offered in the inbox alone: no e-mail, push or chat platform. Mirrors the
 * backend's `_build_togglable_pairs`, which offers them nothing else.
 */
export const IN_APP_ONLY_EVENTS: ReadonlySet<string> = new Set(["memory_deadline_change"]);

/**
 * Room events never arrive by e-mail: a mention or a thread reply is read in
 * the room or not at all, so the matrix offers no switch for it.
 */
export const NO_EMAIL_EVENTS: ReadonlySet<string> = new Set(["room_mention", "room_thread_reply"]);

/**
 * Whether the matrix draws a switch for this pair: every event offers every channel
 * but legacy e-mail, and an inbox-only event offers the inbox alone.
 */
export function offersChannel(eventType: string, channel: NotificationChannel): boolean {
  if (IN_APP_ONLY_EVENTS.has(eventType)) return channel === "in_app";
  return (
    channel !== "email" || (!LEGACY_EMAIL_EVENTS.has(eventType) && !NO_EMAIL_EVENTS.has(eventType))
  );
}

/** The `channel` select value the copy keys on: the three fixed columns by name, any chat platform as `other`. */
export function channelSelector(
  channel: NotificationChannel,
): "in_app" | "email" | "push" | "other" {
  return channel === "in_app" || channel === "email" || channel === "push" ? channel : "other";
}

/**
 * What a preset writes. "all" turns every offered email and push channel on;
 * "important" keeps only the events that ask something of the person or say something
 * broke, so a phone buzzes for those alone. The in-app inbox stays on in both - it is
 * where everything can still be read - and a chat platform's column is left as it is.
 */
export type NotificationPreset = "all" | "important";
export const NOTIFICATION_PRESETS = [
  "all",
  "important",
] as const satisfies readonly NotificationPreset[];

export const IMPORTANT_EVENTS: ReadonlySet<string> = new Set([
  "run_failed",
  "mentioned",
  "budget_warning",
  "budget_exceeded",
  "approval_requested",
  "mcp_server_down",
  "ingestion_failed",
  "eval_suite_failed",
  "workflow_input_requested",
  "workflow_log_alert",
  "capability_requested",
  "artifact_share_requested",
  "channel_binding_requested",
  "content_reported",
  "table_cells_review",
]);

const PRESET_CHANNELS = [
  "in_app",
  "email",
  "push",
] as const satisfies readonly NotificationChannel[];

export function presetPairs(
  preset: NotificationPreset,
): { event_type: string; channel: NotificationChannel; enabled: boolean }[] {
  return PREFERENCE_EVENTS.flatMap((event) =>
    PRESET_CHANNELS.filter((channel) => offersChannel(event.eventType, channel)).map((channel) => ({
      event_type: event.eventType,
      channel,
      enabled: channel === "in_app" || preset === "all" || IMPORTANT_EVENTS.has(event.eventType),
    })),
  );
}

/** The preset the stored switches match, or null when somebody set them by hand. */
export function matchingPreset(
  isEnabled: (eventType: string, channel: NotificationChannel) => boolean,
): NotificationPreset | null {
  return (
    NOTIFICATION_PRESETS.find((preset) =>
      presetPairs(preset).every(
        (pair) => isEnabled(pair.event_type, pair.channel) === pair.enabled,
      ),
    ) ?? null
  );
}
