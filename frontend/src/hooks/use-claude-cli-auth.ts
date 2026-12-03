"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { cancelClaudeCliAuth, openClaudeCliAuth } from "@/lib/desktop/commands";
import { listenShell } from "@/lib/desktop/shell";
import { useAuthStore } from "@/stores/auth-store";

const FINISHED_EVENT = "claude-cli-auth-finished";

/** Starts local auth windows without exposing their CLI output to the server page. */
export function useClaudeCliAuth(userId: string | null, refetch: () => Promise<unknown>) {
  const accessToken = useAuthStore((state) => state.accessToken);
  const [error, setError] = useState<unknown>(null);
  const [opening, setOpening] = useState(false);
  const openingRef = useRef(false);
  const currentUserId = useRef(userId);
  const activeSession = useRef<{ userId: string; id: string } | null>(null);
  currentUserId.current = userId;

  useEffect(() => {
    const active = activeSession.current;
    if (active && active.userId !== userId) {
      activeSession.current = null;
      void cancelClaudeCliAuth(active.id).catch(setError);
    }
  }, [userId]);

  useEffect(() => {
    let mounted = true;
    let unlisten: (() => void) | undefined;
    void listenShell(FINISHED_EVENT, ({ payload }) => {
      if (typeof payload !== "string") return;
      if (activeSession.current?.id === payload) activeSession.current = null;
      void refetch();
    }).then((stop) => {
      if (mounted) unlisten = stop;
      else stop();
    }).catch(() => undefined);
    return () => { mounted = false; unlisten?.(); };
  }, [refetch]);

  const open = useCallback(async () => {
    if (!userId || !accessToken || openingRef.current) return;
    openingRef.current = true;
    setOpening(true);
    setError(null);
    try {
      const owner = userId;
      const id = await openClaudeCliAuth(accessToken);
      if (currentUserId.current !== owner) await cancelClaudeCliAuth(id);
      else activeSession.current = { userId: owner, id };
    } catch (reason) {
      setError(reason);
    } finally {
      openingRef.current = false;
      setOpening(false);
    }
  }, [userId, accessToken]);

  return { error, opening, canOpen: Boolean(userId && accessToken), open };
}
