"use client";

import { ProjectAvatar } from "@/components/projects/project-avatar";

import { useEffect } from "react";
import Link from "next/link";
import { X } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { useProjectFolder } from "@/hooks/use-project-folder";
import { useShell } from "@/hooks/use-shell";
import { isDesktopShell } from "@/lib/desktop/shell";
import { useWorkOnStore } from "@/stores/work-on-store";
import { ProjectPickerDialog } from "@/components/projects/project-picker-dialog";
import { useProjectOfConversation } from "@/hooks/use-projects";
import { getProject } from "@/lib/projects-api";
import { ROUTES } from "@/lib/constants";
import { qk } from "@/lib/query-keys";
import { apiClient } from "@/lib/api-client";
import { useAgentSelectionStore, useConversationStore } from "@/stores";

/**
 * The project a chat is in, above the composer.
 *
 * Before the first message it is a choice - picked from the `+`, or arriving as
 * `?project=` from a project's New chat - and can be dropped. Once the chat
 * exists it is a fact, and a link to the project's files and instructions.
 */
export function ProjectChip({
  conversationId,
  pickerOpen,
  onPickerOpenChange,
  readOnly = false,
  enabled = true,
}: {
  conversationId: string | null;
  pickerOpen: boolean;
  onPickerOpenChange: (open: boolean) => void;
  /** False where the chat cannot be in a project: a Builder test, an agent's own page. */
  enabled?: boolean;
  /** The thread is somebody else's, or its access is not known yet: the project can't be moved. */
  readOnly?: boolean;
}) {
  const t = useTranslations("projects");
  const queryClient = useQueryClient();
  const storedPending = useConversationStore((state) => state.pendingProjectId);
  const pending = enabled ? storedPending : null;
  const setPending = useConversationStore((state) => state.setPendingProjectId);
  const selectAgent = useAgentSelectionStore((state) => state.select);

  const { data: started } = useProjectOfConversation(enabled ? conversationId : null);
  const projectId = !enabled ? null : conversationId === null ? pending : (started ?? null);

  const move = useMutation({
    mutationFn: (nextProjectId: string | null) =>
      apiClient.patch(`/conversations/${conversationId}`, { project_id: nextProjectId }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: qk.conversations.all() }),
        queryClient.invalidateQueries({
          queryKey: qk.conversations.messages(conversationId ?? ""),
        }),
        queryClient.invalidateQueries({
          queryKey: qk.conversations.projectOf(conversationId ?? ""),
        }),
        queryClient.invalidateQueries({ queryKey: qk.projects.all() }),
      ]);
      onPickerOpenChange(false);
      toast.success(t("moved"));
    },
    onError: () => toast.error(t("moveFailed")),
  });

  const shell = useShell();
  const local = useProjectFolder(projectId);
  const { data: project, isError: unreadable } = useQuery({
    queryKey: qk.projects.detail(projectId ?? ""),
    queryFn: () => getProject(projectId as string),
    enabled: projectId !== null,
    retry: false,
  });

  // A choice that cannot be read - a deleted project, one no longer shared, a
  // mangled link - is dropped: kept, it drew no chip to clear it by and every
  // first message was refused for it.
  useEffect(() => {
    if (conversationId === null && pending !== null && unreadable) setPending(null);
  }, [conversationId, pending, unreadable, setPending]);
  useEffect(() => {
    if (conversationId !== null || !isDesktopShell(shell) || !local.available) return;
    if (pending === null) {
      useWorkOnStore.getState().applyProject(null, null);
    } else if (local.scopeKey !== null) {
      // This personal preference is independent of metadata loading. The server
      // still checks project access before starting any local operation.
      useWorkOnStore.getState().applyProject(local.scopeKey, local.target);
    }
  }, [conversationId, shell, local.available, local.scopeKey, local.target, pending]);

  return (
    <>
      {projectId !== null && project && (
        // The agent picker's own chip beside it - its fill, its radius, a 24px
        // mark where the avatar sits - so the two read as one row of choices.
        <span className="bg-foreground/[0.06] text-foreground inline-flex max-w-48 min-w-0 items-center gap-1.5 rounded-lg py-1 pr-1.5 pl-1">
          <ProjectAvatar name={project.name} size="sm" />
          {conversationId === null ? (
            <Link
              href={ROUTES.PROJECT_DETAIL(project.id)}
              className="truncate text-sm font-medium hover:underline"
            >
              {project.name}
            </Link>
          ) : readOnly ? (
            <span className="truncate text-sm font-medium">{project.name}</span>
          ) : (
            <button
              type="button"
              className="truncate text-left text-sm font-medium hover:underline"
              onClick={() => onPickerOpenChange(true)}
              aria-label={t("changeProject", { name: project.name })}
            >
              {project.name}
            </button>
          )}
          {conversationId === null && (
            <button
              type="button"
              aria-label={t("leaveProject", { name: project.name })}
              onClick={() => setPending(null)}
              className="text-muted-foreground hover:text-foreground rounded-full p-0.5"
            >
              <X className="h-3 w-3" aria-hidden />
            </button>
          )}
        </span>
      )}
      <ProjectPickerDialog
        open={pickerOpen}
        onOpenChange={onPickerOpenChange}
        selectedId={projectId}
        onPick={(picked) => {
          if (conversationId !== null) {
            move.mutate(picked?.id ?? null);
            return;
          }
          setPending(picked?.id ?? null);
          if (picked?.default_agent_id) selectAgent(picked.default_agent_id);
        }}
      />
    </>
  );
}
