"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelClaudeCliRuntime,
  openClaudeCliRuntime,
  startClaudeCliRuntime,
} from "@/lib/desktop/commands";
import { listenShell } from "@/lib/desktop/shell";
import { useAuthStore } from "@/stores/auth-store";

const FINISHED_EVENT = "claude-cli-runtime-finished";

/** Opens a private local terminal for the current conversation only. */
export function useClaudeCliRuntime(
  enabled: boolean,
  userId: string | null,
  conversationId: string | null,
  root: string | null,
) {
  const accessToken = useAuthStore((state) => state.accessToken);
  const [error, setError] = useState<unknown>(null);
  const [opening, setOpening] = useState(false);
  const openingRef = useRef(false);
  const mounted = useRef(true);
  const current = useRef({ enabled, userId, conversationId, root });
  const active = useRef<{
    userId: string;
    conversationId: string;
    root: string;
    id: string;
  } | null>(null);
  current.current = { enabled, userId, conversationId, root };

  useEffect(() => {
    const session = active.current;
    if (
      session &&
      (!enabled ||
        session.userId !== userId ||
        session.conversationId !== conversationId ||
        session.root !== root)
    ) {
      active.current = null;
      void cancelClaudeCliRuntime(session.id).catch((reason) => {
        if (mounted.current) setError(reason);
      });
    }
  }, [enabled, userId, conversationId, root]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      // The native terminal owns the running process after it opens. Closing the
      // chat controls must not terminate a session in its separate window.
      active.current = null;
    };
  }, []);

  useEffect(() => {
    let mounted = true;
    let unlisten: (() => void) | undefined;
    void listenShell(FINISHED_EVENT, ({ payload }) => {
      if (typeof payload === "string" && active.current?.id === payload) active.current = null;
    }).then((stop) => {
      if (mounted) unlisten = stop;
      else stop();
    }).catch(() => undefined);
    return () => { mounted = false; unlisten?.(); };
  }, []);

  const open = useCallback(async () => {
    if (
      !enabled ||
      !userId ||
      !conversationId ||
      !root ||
      !accessToken ||
      openingRef.current
    ) return;
    openingRef.current = true;
    setOpening(true);
    setError(null);
    try {
      const owner = { userId, conversationId, root };
      const id = await openClaudeCliRuntime(accessToken, conversationId, root);
      const now = current.current;
      if (
        !now.enabled ||
        !mounted.current ||
        now.userId !== owner.userId ||
        now.conversationId !== owner.conversationId ||
        now.root !== owner.root
      ) {
        await cancelClaudeCliRuntime(id);
      } else {
        active.current = { ...owner, id };
        try {
          await startClaudeCliRuntime(id, conversationId, root);
          const latest = current.current;
          if (
            !latest.enabled ||
            !mounted.current ||
            latest.userId !== owner.userId ||
            latest.conversationId !== owner.conversationId ||
            latest.root !== owner.root
          ) {
            if (active.current?.id === id) active.current = null;
            await cancelClaudeCliRuntime(id);
          }
        } catch (reason) {
          if (active.current?.id === id) active.current = null;
          await cancelClaudeCliRuntime(id).catch(() => undefined);
          const latest = current.current;
          if (
            mounted.current &&
            latest.enabled &&
            latest.userId === owner.userId &&
            latest.conversationId === owner.conversationId &&
            latest.root === owner.root
          ) {
            setError(reason);
          }
        }
      }
    } catch (reason) {
      if (mounted.current) setError(reason);
    } finally {
      openingRef.current = false;
      if (mounted.current) setOpening(false);
    }
  }, [enabled, userId, conversationId, root, accessToken]);

  return {
    error,
    opening,
    canOpen: Boolean(enabled && userId && conversationId && root && accessToken),
    open,
  };
}
