// SPDX-License-Identifier: GPL-3.0-only
// Persist account/generation UUIDs, revocations and send-attempt digests.
import { createHash, randomUUID } from 'node:crypto';
import { closeSync, constants, fstatSync, fsyncSync, openSync, readFileSync, writeSync } from 'node:fs';

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
type Revoke = {account:string; generation:string; operation:'revoke'};
type Send = {account:string; generation:string; operation:'send'; send_key:string};
type Qr = {account:string; generation:string; operation:'qr'; qr_key:string; sequence:number; expires:number};
type Entry = Revoke | Send | Qr;
const MAX_BYTES = 16 * 1024 * 1024;
const SEND_KEY = /^[a-f0-9]{64}$/;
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
  private readonly attempts = new Set<string>();
  private readonly qrSequences = new Map<string, {sequence:number; expires:number}>();
  private readonly qrLatest = new Map<string, number>();
  private readonly queues = new Map<string, Promise<void>>();
  private poisoned = false;

  constructor(path: string | number) {
    this.fd = typeof path === 'number' ? path : openSync(path, constants.O_RDWR | constants.O_APPEND | constants.O_NOFOLLOW);
    try {
      const stat = fstatSync(this.fd);
      if (!stat.isFile() || stat.size > MAX_BYTES) throw new JournalError();
      const bytes = readFileSync(this.fd);
      if (bytes.length > MAX_BYTES) throw new JournalError();
      const text = bytes.toString('utf8');
      if (text && !text.endsWith('\n')) throw new JournalError();
      for (const line of text.split('\n').filter(Boolean)) {
        const record: unknown = JSON.parse(line);
        if (!record || typeof record !== 'object' || Array.isArray(record)) throw new JournalError();
        const r = record as Record<string, unknown>;
        if (!valid(r.account) || !valid(r.generation)) throw new JournalError();
        let entry: Entry;
        if (r.operation === 'revoke' && Object.keys(r).sort().join(',') === 'account,checksum,generation,operation') {
          entry = {account:r.account,generation:r.generation,operation:'revoke'};
        } else if (r.operation === 'send' && Object.keys(r).sort().join(',') === 'account,checksum,generation,operation,send_key' &&
                   typeof r.send_key === 'string' && SEND_KEY.test(r.send_key)) {
          entry = {account:r.account,generation:r.generation,operation:'send',send_key:r.send_key};
        } else if (r.operation === 'qr' && Object.keys(r).sort().join(',') === 'account,checksum,expires,generation,operation,qr_key,sequence' &&
                   typeof r.qr_key === 'string' && SEND_KEY.test(r.qr_key) &&
                   typeof r.sequence === 'number' && Number.isSafeInteger(r.sequence) && r.sequence > 0 &&
                   typeof r.expires === 'number' && Number.isSafeInteger(r.expires) && r.expires > 0) {
          entry = {account:r.account,generation:r.generation,operation:'qr',qr_key:r.qr_key,sequence:r.sequence,expires:r.expires};
        } else throw new JournalError();
        if (r.checksum !== digest(JSON.stringify(entry))) throw new JournalError();
        if (entry.operation === 'revoke') this.revoked.add(key(entry.account,entry.generation));
        else if (entry.operation === 'send') this.attempts.add(key(entry.account,entry.generation)+':'+entry.send_key);
        else {
          const id = key(entry.account,entry.generation);
          const qrId = id+':'+entry.qr_key;
          if (this.qrSequences.has(qrId) || entry.sequence !== (this.qrLatest.get(id) ?? 0) + 1) throw new JournalError();
          this.qrSequences.set(qrId,{sequence:entry.sequence,expires:entry.expires});
          this.qrLatest.set(id,entry.sequence);
        }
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
  // Event-driven socket closure shares the account queue, including when a
  // journal is poisoned: retaining a live transport is never a safe fallback.
  async closeFromEvent<T>(account: string, close: () => Promise<T>): Promise<T> {
    account = account.toLowerCase();
    if (!valid(account)) throw new JournalError();
    return this.serial(account, close);
  }
  async start<T>(account: string, generation: string, boot: string, open: () => Promise<T>, expires?: number, authorize?: () => Promise<void>): Promise<T> {
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    return this.serial(account, async () => {
      if (authorize) await authorize();
      this.admit(account,generation,boot);
      if (expires !== undefined && Date.now() >= expires * 1000) throw new JournalError();
      if (this.revoked.has(key(account,generation))) throw new JournalError();
      return open();
    });
  }
  private append(entry: Entry) {
    const body = JSON.stringify(entry);
    const bytes = Buffer.from(JSON.stringify({...entry,checksum:digest(body)})+'\n');
    try {
      if (fstatSync(this.fd).size + bytes.length > MAX_BYTES) throw new JournalError();
      if (writeSync(this.fd,bytes) !== bytes.length) throw new JournalError();
      fsyncSync(this.fd);
    } catch { this.poisoned = true; throw new JournalError(); }
  }
  async reserveQr(account: string, generation: string, boot: string, qrKey: string, expires: number): Promise<{sequence:number; expires:number}> {
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    return this.serial(account, async () => {
      this.admit(account,generation,boot);
      const id = key(account,generation);
      if (this.revoked.has(id) || !SEND_KEY.test(qrKey) || !Number.isSafeInteger(expires) || expires <= 0) throw new JournalError();
      const qrId = id+':'+qrKey;
      const old = this.qrSequences.get(qrId);
      if (old !== undefined) return old;
      const sequence = (this.qrLatest.get(id) ?? 0) + 1;
      if (!Number.isSafeInteger(sequence)) throw new JournalError();
      this.append({account,generation,operation:'qr',qr_key:qrKey,sequence,expires});
      this.qrSequences.set(qrId,{sequence,expires});
      this.qrLatest.set(id,sequence);
      return {sequence,expires};
    });
  }
  async reserveSend<T>(account: string, generation: string, boot: string, sendKey: string,
                       check: () => void, begin: () => {operation: Promise<T>}, expires?: number, authorize?: () => Promise<void>): Promise<{operation: Promise<T>}> {
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    return this.serial(account, async () => {
      if (authorize) await authorize();
      this.admit(account,generation,boot);
      if (expires !== undefined && Date.now() >= expires * 1000) throw new JournalError();
      if (this.revoked.has(key(account,generation)) || !SEND_KEY.test(sendKey)) throw new JournalError();
      const attempt = key(account,generation)+':'+sendKey;
      check();
      if (this.attempts.has(attempt)) throw new JournalError();
      this.append({account,generation,operation:'send',send_key:sendKey});
      this.attempts.add(attempt);
      return begin();
    });
  }
  async revoke<T>(account: string, generation: string, boot: string, close: () => Promise<T>, expires?: number, authorize?: () => Promise<void>): Promise<T> {
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    return this.serial(account, async () => {
      // A stale caller must never close this owner. A valid stop still closes
      // its transport if the journal is full or poisoned, without a proof.
      if (authorize) await authorize();
      if (!valid(account) || !valid(generation) || boot !== this.boot ||
          (expires !== undefined && Date.now() >= expires * 1000)) throw new JournalError();
      if (this.poisoned) { await close(); throw new JournalError(); }
      const id = key(account,generation);
      if (!this.revoked.has(id)) {
        try { this.append({account,generation,operation:'revoke'}); }
        catch (error) { await close(); throw error; }
        this.revoked.add(id);
      }
      return close();
    });
  }
}
