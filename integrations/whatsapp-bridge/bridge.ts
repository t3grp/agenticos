// SPDX-License-Identifier: GPL-3.0-only
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import makeWASocket, { DisconnectReason } from 'baileys';
import type { AuthenticationState, Contact, WAMessage } from 'baileys';
import { memoryAuth } from './auth.ts';
import type { CommandJournal } from './command_journal.ts';

export class Refused extends Error {
  status: number;
  constructor(status: number) { super('bridge_request_refused'); this.status = status; }
}
const silent = {
  level: 'silent', child() { return this; },
  trace() {}, debug() {}, info() {}, warn() {}, error() {}
};
const DEFAULT_LOGOUT_TIMEOUT_MS = 8_000;
export const defaultSocket = (auth: AuthenticationState) => makeWASocket({
  auth, logger: silent, emitOwnEvents: false, markOnlineOnConnect: false,
  syncFullHistory: false, shouldSyncHistoryMessage: () => false,
  getMessage: async () => undefined
});
type Socket = Pick<ReturnType<typeof defaultSocket>, 'ev'|'user'|'sendMessage'|'logout'|'end'>;
type SocketFactory = (state: AuthenticationState) => Socket;
type Callback = (route: 'auth-state'|'status'|'message', body: Record<string, unknown>) => Promise<void>;
type StopOutcome = { state: 'stopped' } | { state: 'pending'; request_sent: boolean };
type Session = {
  account: string; generation: string; allowed: Set<string>; admittedChats: Set<string>;
  contacts: Map<string, string>; auth: ReturnType<typeof memoryAuth>;
  socket?: Socket; open: boolean; retries: number; timer?: NodeJS.Timeout;
  lastSent: number; busy: boolean;
};
type Cleanup = {
  account: string; generation: string; session?: Session;
  inFlight?: Promise<StopOutcome>; inFlightLogout?: boolean;
};
export function directJid(value: unknown): string | undefined {
  if (typeof value !== 'string') return;
  const match = /^(\d{1,20})(?::\d{1,5})?@(s\.whatsapp\.net|lid)$/.exec(value);
  return match && match[0] === value ? match[1] + '@' + match[2] : undefined;
}
export function fitsText(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 && Buffer.byteLength(value) <= 16_384;
}
export class Bridge {
  readonly sessions = new Map<string, Session>();
  readonly factory: SocketFactory;
  readonly callback: Callback;
  readonly secret: string;
  private readonly logoutTimeoutMs: number;
  private readonly journal?: CommandJournal;
  private readonly cleanups = new Map<string, Cleanup>();
  private readonly revoked = new Set<string>();
  private readonly closedSockets = new WeakSet<Socket>();
  private readonly currentGenerations = new Map<string, string>();
  constructor(
    secret: string, callback: Callback, factory: SocketFactory = defaultSocket,
    logoutTimeoutMs = DEFAULT_LOGOUT_TIMEOUT_MS, journal?: CommandJournal
  ) {
    this.secret = secret; this.callback = callback; this.factory = factory;
    this.logoutTimeoutMs = logoutTimeoutMs; this.journal = journal;
  }
  ownsJournal(journal: CommandJournal) { return this.journal === journal; }
  private generationKey(account: string, generation: string) {
    return account + ':' + generation;
  }
  private call(s: Session, route: Parameters<Callback>[0], fields: Record<string, unknown>) {
    if (this.sessions.get(s.account) !== s) throw new Refused(409);
    return this.callback(route, {account_id: s.account, generation: s.generation, ...fields});
  }
  private require(account: string, generation: string) {
    const s = this.sessions.get(account);
    if (!s || s.generation !== generation) throw new Refused(409);
    return s;
  }
  private mac(s: Session, nonce: string) {
    return createHmac('sha256', this.secret).update(['echo',s.account,s.generation,nonce].join(':')).digest('hex').slice(0,20).toUpperCase();
  }
  private isEcho(s: Session, id: string) {
    if (!/^A319[A-F0-9]{44}$/.test(id)) return false;
    return timingSafeEqual(Buffer.from(id.slice(28)), Buffer.from(this.mac(s, id.slice(4,28))));
  }
  private self(s: Session, jid: string) {
    return jid === directJid(s.socket?.user?.id) || jid === directJid(s.socket?.user?.lid);
  }
  async start(account: string, generation: string, saved: object|null, allowed: string[], boot?: string) {
    if (this.journal) return this.journal.start(account,generation,boot ?? '',
      () => this.startInner(account,generation,saved,allowed));
    return this.startInner(account,generation,saved,allowed);
  }
  private async startInner(account: string, generation: string, saved: object|null, allowed: string[]) {
    const key = this.generationKey(account,generation);
    if (this.revoked.has(key) || this.cleanups.has(key)) throw new Refused(409);
    const currentGeneration = this.currentGenerations.get(account);
    if (currentGeneration && currentGeneration !== generation) throw new Refused(409);
    const existing = this.sessions.get(account);
    if (existing) {
      if (existing.generation !== generation || !existing.socket && !existing.timer) throw new Refused(409);
      existing.allowed = new Set(allowed);
      return;
    }
    this.currentGenerations.set(account,generation);
    const s: Session = {
      account, generation, allowed: new Set(allowed), contacts: new Map(), admittedChats: new Set(),
      open: false, retries: 0, lastSent: 0, busy: false,
      auth: memoryAuth(saved, async auth_state => {
        try { await this.call(s,'auth-state',{auth_state}); }
        catch (error) { this.fail(s,'state_write_failed'); throw error; }
      })
    };
    this.sessions.set(account, s);
    try { this.connect(s); } catch {
      this.transferToCleanup(s);
      void this.stopInner(account,generation,false);
      throw new Refused(502);
    }
  }
  private fail(s: Session, reason: string) {
    if (this.sessions.get(s.account) !== s) return;
    void this.call(s,'status',{state:'error',error_code:reason}).catch(() => {});
    this.transferToCleanup(s);
    void this.stopInner(s.account,s.generation,false);
  }
  private connect(s: Session) {
    const socket = this.factory(s.auth.state);
    s.socket = socket;
    socket.ev.on('connection.update', update => {
      if (update.connection === 'close') this.closedSockets.add(socket);
    });
    const current = () => this.sessions.get(s.account) === s && s.socket === socket;
    socket.ev.on('creds.update', partial => {
      if (!current()) return;
      Object.assign(s.auth.state.creds, partial);
      void s.auth.persist().catch(() => this.fail(s,'state_write_failed'));
    });
    let eventQueue = Promise.resolve();
    const handle = (action: () => Promise<void>) => {
      eventQueue = eventQueue.then(async () => { if (current()) await action(); })
        .catch(() => { if (current()) this.fail(s,'callback_failed'); });
    };
    socket.ev.on('connection.update', update => handle(async () => {
      if (update.qr) await this.call(s,'status',{state:'pairing',qr:update.qr});
      if (update.connection === 'open') {
        const self = directJid(socket.user?.id);
        if (!self) throw new Refused(502);
        await s.auth.persist();
        await this.call(s,'status',{state:'authenticated',self_jid:self});
        s.open = true; s.retries = 0;
      }
      if (update.connection === 'close') {
        s.open = false;
        const reason = (update.lastDisconnect?.error as {output?:{statusCode?:number}})?.output?.statusCode;
        if (reason === DisconnectReason.loggedOut || ++s.retries > 5) {
          await this.call(s,'status',{state:'disconnected'});
          this.transferToCleanup(s);
          void this.stopInner(s.account,s.generation,false);
          return;
        }
        await s.auth.flush();
        if (!current()) return;
        s.socket = undefined;
        s.timer = setTimeout(() => {
          if (this.sessions.get(s.account) !== s) return;
          s.timer = undefined;
          if (this.journal) {
            void this.journal.start(s.account,s.generation,this.journal.boot,async () => {
              if (this.sessions.get(s.account) === s) this.connect(s);
            }).catch(() => this.fail(s,'reconnect_failed'));
          } else {
            try { this.connect(s); } catch { this.fail(s,'reconnect_failed'); }
          }
        }, Math.min(20_000, 500 * 2 ** s.retries));
      }
    }));
    const remember = (items: Partial<Contact>[]) => {
      if (!current()) return;
      for (const item of items) {
        const jid = directJid(item.id);
        if (jid && (s.contacts.size < 1000 || s.contacts.has(jid))) {
          s.contacts.set(jid,(item.name || item.notify || '').slice(0,120));
        }
      }
    };
    socket.ev.on('contacts.upsert',remember);
    socket.ev.on('contacts.update',remember);
    socket.ev.on('messages.upsert', event => {
      if (event.type !== 'notify') return;
      for (const m of event.messages) {
        // Discard out-of-scope chats before passing work to the async callback queue.
        const chat = directJid(m.key.remoteJid);
        if (chat && (this.self(s,chat) || s.allowed.has(chat))) handle(() => this.receive(s,chat,m));
      }
    });
  }
  private async receive(s: Session, chat: string, m: WAMessage) {
    const self = this.self(s,chat);
    const fromMe = m.key.fromMe === true;
    const id = m.key.id;
    if (!s.open || (!self && !s.allowed.has(chat)) || fromMe && !self || self && !fromMe ||
        !id || id.length > 200 || this.isEcho(s,id)) return;
    const body = m.message?.conversation ?? m.message?.extendedTextMessage?.text;
    if (!fitsText(body)) return;
    await s.auth.flush();
    if (s.admittedChats.size >= 1000 && !s.admittedChats.has(chat)) {
      s.admittedChats.delete(s.admittedChats.values().next().value!);
    }
    s.admittedChats.add(chat);
    await this.call(s,'message',{message_id:id,chat_id:chat,sender_id:chat,is_self_chat:self,from_me:fromMe,text:body});
  }
  contacts(account: string, generation: string) {
    return Array.from(this.require(account,generation).contacts, ([jid,name]) => ({jid,name}));
  }
  async send(account: string, generation: string, chat: string, text: string) {
    const s = this.require(account,generation);
    if (!s.open || !s.socket) throw new Refused(409);
    if ((!this.self(s,chat) && !s.allowed.has(chat)) || !s.admittedChats.has(chat)) throw new Refused(403);
    if (!fitsText(text)) throw new Refused(400);
    if (s.busy || Date.now() - s.lastSent < 1500) throw new Refused(429);
    s.busy = true; s.lastSent = Date.now();
    const nonce = randomBytes(12).toString('hex').toUpperCase();
    const id = 'A319'+nonce+this.mac(s,nonce);
    try {
      await s.socket.sendMessage(chat,{text},{messageId:id});
      return id;
    } finally { s.busy = false; }
  }
  private logoutSession(account: string, generation: string, saved: object): Session {
    return {
      account, generation, allowed: new Set(), contacts: new Map(), admittedChats: new Set(),
      auth: memoryAuth(saved,async () => {}),
      open: false, retries: 0, lastSent: 0, busy: false
    };
  }
  private waitForSocketOpen(socket: Socket): { promise: Promise<boolean>; cancel: () => void } {
    let cancel = () => {};
    const promise = new Promise<boolean>(resolve => {
      let settled = false;
      let onUpdate: (update: {connection?: string}) => void;
      const finish = (opened: boolean) => {
        if (settled) return;
        settled = true;
        socket.ev.off('connection.update',onUpdate);
        resolve(opened);
      };
      onUpdate = (update: {connection?: string}) => {
        if (update.connection === 'open') finish(true);
        else if (update.connection === 'close') finish(false);
      };
      cancel = () => finish(false);
      socket.ev.on('connection.update',onUpdate);
    });
    return {promise,cancel};
  }
  // Transfer ownership before removing an active session: cleanup must retain
  // every socket until a close event proves it is no longer live.
  private transferToCleanup(s: Session): Cleanup {
    const key = this.generationKey(s.account,s.generation);
    let cleanup = this.cleanups.get(key);
    if (!cleanup) {
      cleanup = {account:s.account,generation:s.generation,session:s};
      this.cleanups.set(key,cleanup);
    }
    if (this.sessions.get(s.account) === s) this.sessions.delete(s.account);
    if (s.timer) clearTimeout(s.timer);
    s.timer = undefined;
    return cleanup;
  }
  private async closeSocket(socket: Socket): Promise<boolean> {
    if (this.closedSockets.has(socket)) return true;
    return new Promise<boolean>(resolve => {
      let settled = false;
      let timeout: NodeJS.Timeout | undefined;
      const finish = (closed: boolean) => {
        if (settled) return;
        settled = true;
        if (timeout) clearTimeout(timeout);
        socket.ev.off('connection.update',onUpdate);
        resolve(closed);
      };
      const onUpdate = (update: {connection?: string}) => {
        if (update.connection === 'close') {
          this.closedSockets.add(socket);
          finish(true);
        }
      };
      try {
        socket.ev.on('connection.update',onUpdate);
        timeout = setTimeout(() => finish(false),this.logoutTimeoutMs);
        socket.end(undefined);
      } catch { finish(false); }
    });
  }
  private async closeCleanup(cleanup: Cleanup): Promise<boolean> {
    const s = cleanup.session;
    if (!s) return true;
    if (s.socket && !await this.closeSocket(s.socket)) return false;
    s.socket = undefined;
    cleanup.session = undefined;
    return true;
  }
  private async attemptLogout(cleanup: Cleanup): Promise<StopOutcome> {
    const s = cleanup.session;
    if (!s) return {state:'pending',request_sent:false};
    const jid = s.auth.state.creds.me?.id;
    if (!jid || !directJid(jid)) {
      await this.closeCleanup(cleanup);
      return {state:'pending',request_sent:false};
    }
    let socket = s.socket;
    if (!socket && this.journal) {
      cleanup.session = undefined;
      return {state:'pending',request_sent:false};
    }
    if (!socket) {
      try {
        socket = this.factory(s.auth.state);
        s.socket = socket;
        socket.ev.on('connection.update', update => {
          if (update.connection === 'close') this.closedSockets.add(socket!);
          if (update.connection === 'open') s.open = true;
        });
      } catch {
        return {state:'pending',request_sent:false};
      }
    }
    if (this.closedSockets.has(socket)) {
      await this.closeCleanup(cleanup);
      return {state:'pending',request_sent:false};
    }
    let timeout: NodeJS.Timeout | undefined;
    const readiness = s.open ? undefined : this.waitForSocketOpen(socket);
    let requestSent = false;
    try {
      requestSent = await Promise.race([
        Promise.resolve().then(async () => {
          if (readiness && !await readiness.promise) return false;
          await socket.logout();
          return true;
        }).catch(() => {
          // Baileys may emit this locally after sending logout; it is not proof
          // that WhatsApp removed the linked device.
          return false;
        }),
        new Promise<boolean>(resolve => {
          timeout = setTimeout(() => resolve(false),this.logoutTimeoutMs);
        })
      ]);
    } finally {
      if (timeout) clearTimeout(timeout);
      readiness?.cancel();
    }
    await this.closeCleanup(cleanup);
    return {state:'pending',request_sent:requestSent};
  }
  async stop(account: string, generation: string, logout: boolean, saved?: object|null, boot?: string): Promise<StopOutcome> {
    if (logout && this.journal) return this.journal.revoke(account,generation,boot ?? '',
      () => this.stopInner(account,generation,logout,saved));
    return this.stopInner(account,generation,logout,saved);
  }
  private async stopInner(account: string, generation: string, logout: boolean, saved?: object|null): Promise<StopOutcome> {
    const key = this.generationKey(account,generation);
    if (!logout) {
      const active = this.sessions.get(account);
      const cleanup = active?.generation === generation
        ? this.transferToCleanup(active) : this.cleanups.get(key);
      if (!cleanup) return {state:'stopped'};
      if (cleanup.inFlight) return cleanup.inFlight;
      const operation = (async (): Promise<StopOutcome> => {
        if (!await this.closeCleanup(cleanup)) return {state:'pending',request_sent:false};
        if (this.currentGenerations.get(account) === generation) this.currentGenerations.delete(account);
        return {state:'stopped'};
      })();
      cleanup.inFlight = operation;
      cleanup.inFlightLogout = false;
      try { return await operation; }
      finally {
        cleanup.inFlight = undefined;
        cleanup.inFlightLogout = undefined;
        if (!cleanup.session) this.cleanups.delete(key);
      }
    }
    this.revoked.add(key);
    if (this.currentGenerations.get(account) === generation) this.currentGenerations.delete(account);
    let cleanup = this.cleanups.get(key);
    if (!cleanup) {
      const active = this.sessions.get(account);
      cleanup = active?.generation === generation
        ? this.transferToCleanup(active) : {account,generation};
      this.cleanups.set(key,cleanup);
    }
    if (cleanup.inFlight) {
      if (cleanup.inFlightLogout) return cleanup.inFlight;
      await cleanup.inFlight;
      return {state:'pending',request_sent:false};
    }
    if (!cleanup.session && saved) {
      try { cleanup.session = this.logoutSession(account,generation,saved); }
      catch {
        this.cleanups.delete(key);
        return {state:'pending',request_sent:false};
      }
    }
    const operation = Promise.resolve().then(() => this.attemptLogout(cleanup!));
    cleanup.inFlight = operation;
    cleanup.inFlightLogout = true;
    try {
      const outcome = await operation;
      return outcome;
    } finally {
      cleanup.inFlight = undefined;
      cleanup.inFlightLogout = undefined;
      if (!cleanup.session) this.cleanups.delete(key);
    }
  }
}
