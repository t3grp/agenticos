// SPDX-License-Identifier: GPL-3.0-only
import { BufferJSON, initAuthCreds, proto } from 'baileys';
import type { AuthenticationCreds, AuthenticationState, SignalDataTypeMap } from 'baileys';

type StoredValue = SignalDataTypeMap[keyof SignalDataTypeMap];
export type AuthSnapshot = { creds: AuthenticationCreds; keys: Record<string, StoredValue> };

// Baileys mutates binary credentials. Snapshot each write before queuing it so
// asynchronous acknowledgements cannot commit an older ratchet over a newer one.
export function memoryAuth(input: object | null, store: (snapshot: object) => Promise<void>) {
  const saved: AuthSnapshot | null = input && JSON.parse(JSON.stringify(input), BufferJSON.reviver);
  if (saved && (!saved.creds?.noiseKey || !saved.keys || Array.isArray(saved.keys))) {
    throw new Error('invalid_auth_state');
  }
  const creds = saved?.creds ?? initAuthCreds();
  const keys = new Map<string, StoredValue>(Object.entries(saved?.keys ?? {}));
  let tail = Promise.resolve();
  function persist(): Promise<void> {
    const snapshot = JSON.parse(JSON.stringify({ creds, keys: Object.fromEntries(keys) }, BufferJSON.replacer));
    // A failed persist fences the entire connection. Later writes cannot skip it.
    tail = tail.then(() => store(snapshot));
    return tail;
  }
  const state: AuthenticationState = {
    creds,
    keys: {
      get<T extends keyof SignalDataTypeMap>(type: T, ids: string[]) {
        const result: Record<string, SignalDataTypeMap[T]> = Object.create(null);
        for (const id of ids) {
          const value = keys.get(JSON.stringify([type, id]));
          if (value !== undefined) {
            result[id] = (type === 'app-state-sync-key'
              ? proto.Message.AppStateSyncKeyData.fromObject(value as Record<string, unknown>)
              : value) as SignalDataTypeMap[T];
          }
        }
        return result;
      },
      async set(batch) {
        for (const [type, entries] of Object.entries(batch)) {
          for (const [id, value] of Object.entries(entries ?? {})) {
            const key = JSON.stringify([type, id]);
            if (value === null) keys.delete(key);
            else keys.set(key, value);
          }
        }
        await persist();
      }
    }
  };
  return { state, persist, flush: () => tail };
}
