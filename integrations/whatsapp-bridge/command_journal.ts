// SPDX-License-Identifier: GPL-3.0-only
// Only account/generation UUIDs and the revocation operation are persisted.
import { createHash, randomUUID } from 'node:crypto';
import { closeSync, constants, fstatSync, fsyncSync, openSync, readFileSync, writeSync } from 'node:fs';

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
type Operation = 'revoke';
type Entry = {account:string; generation:string; operation:Operation};
function key(account: string, generation: string) { return `${account}:${generation}`; }
function valid(value: unknown): value is string { return typeof value === 'string' && UUID.test(value); }
function digest(body: string) { return createHash('sha256').update(body).digest('hex'); }

export class JournalError extends Error {
  constructor() { super('journal_refused'); }
}

/** A single exclusively owned process appends durable revocations before socket closure. */
export class CommandJournal {
  readonly boot = randomUUID();
  private readonly fd: number;
  private readonly revoked = new Set<string>();
  private readonly queues = new Map<string, Promise<void>>();
  private poisoned = false;

  constructor(path: string | number) {
    this.fd = typeof path === 'number' ? path : openSync(path, constants.O_RDWR | constants.O_APPEND | constants.O_NOFOLLOW);
    try {
      const stat = fstatSync(this.fd);
      if (!stat.isFile() || stat.size > 16 * 1024 * 1024) throw new JournalError();
      const bytes = readFileSync(this.fd);
      if (bytes.length > 16 * 1024 * 1024) throw new JournalError();
      const text = bytes.toString('utf8');
      if (text && !text.endsWith('\n')) throw new JournalError();
      for (const line of text.split('\n').filter(Boolean)) {
        const record: unknown = JSON.parse(line);
        if (!record || typeof record !== 'object' || Array.isArray(record)) throw new JournalError();
        const r = record as Record<string, unknown>;
        if (Object.keys(r).sort().join(',') !== 'account,checksum,generation,operation' ||
            !valid(r.account) || !valid(r.generation) || r.operation !== 'revoke') throw new JournalError();
        const entry: Entry = {account:r.account,generation:r.generation,operation:'revoke'};
        if (r.checksum !== digest(JSON.stringify(entry))) throw new JournalError();
        this.revoked.add(key(entry.account,entry.generation));
      }
      // A predecessor may have exited after write but before its fsync.
      fsyncSync(this.fd);
    } catch {
      closeSync(this.fd);
      throw new JournalError();
    }
  }
  close() { closeSync(this.fd); }
  private async serial<T>(account: string, action: () => Promise<T>): Promise<T> {
    const prior = this.queues.get(account) ?? Promise.resolve();
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const tail = prior.then(() => gate);
    this.queues.set(account,tail);
    await prior;
    try { return await action(); }
    finally { release(); if (this.queues.get(account) === tail) this.queues.delete(account); }
  }
  private admit(account: string, generation: string, boot: string) {
    if (this.poisoned || !valid(account) || !valid(generation) || boot !== this.boot) throw new JournalError();
  }
  async start<T>(account: string, generation: string, boot: string, open: () => Promise<T>): Promise<T> {
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    return this.serial(account, async () => {
      this.admit(account,generation,boot);
      if (this.revoked.has(key(account,generation))) throw new JournalError();
      return open();
    });
  }
  async revoke<T>(account: string, generation: string, boot: string, close: () => Promise<T>): Promise<T> {
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    return this.serial(account, async () => {
      this.admit(account,generation,boot);
      const id = key(account,generation);
      if (!this.revoked.has(id)) {
        const entry: Entry = {account,generation,operation:'revoke'};
        const body = JSON.stringify(entry);
        const bytes = Buffer.from(JSON.stringify({...entry,checksum:digest(body)})+'\n');
        try {
          if (writeSync(this.fd,bytes) !== bytes.length) throw new JournalError();
          fsyncSync(this.fd);
          this.revoked.add(id);
        } catch { this.poisoned = true; throw new JournalError(); }
      }
      return close();
    });
  }
}
