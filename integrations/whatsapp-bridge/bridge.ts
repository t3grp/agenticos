// SPDX-License-Identifier: GPL-3.0-only
import { createHash, createHmac, randomBytes, randomUUID, timingSafeEqual } from 'node:crypto';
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
type Socket = Pick<ReturnType<typeof defaultSocket>, 'ev'|'user'|'sendMessage'|'logout'|'end'|'ws'>;
type SocketFactory = (state: AuthenticationState) => Socket;
type Callback = (route: 'auth-state'|'status'|'message', body: Record<string, unknown>) => Promise<void>;
type Recovery = (account: string, generation: string, boot: string, admissionId: string) => Promise<unknown>;
const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
type StopOutcome = { state: 'stopped' } | { state: 'pending'; request_sent: boolean };
export type LocalProof = {account_id:string; generation:string; boot_id:string; revocation:'fsynced'; closure:'tracked_closed'};
type Admission = {ready: Promise<boolean>; consumed: boolean};
type Session = {
  account: string; generation: string; allowed: Set<string>; admittedChats: Map<string, Admission>;
  contacts: Map<string, string>; auth: ReturnType<typeof memoryAuth>;
  socket?: Socket; open: boolean; retries: number; timer?: NodeJS.Timeout;
  lastSent: number; busy: boolean;
};
type Cleanup = {
  session?: Session;
  closing?: boolean;
  inFlight?: {logout: boolean; outcome: Promise<StopOutcome>};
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
  private readonly recovery?: Recovery;
  private readonly recoveryTimeoutMs: number;
  private readonly checkGeneration?: (account:string, generation:string) => Promise<void>;
  private readonly cleanups = new Map<string, Map<string, Cleanup>>();
  private readonly revoked = new Set<string>();
  private readonly closingSockets = new WeakMap<Socket, Promise<boolean>>();
  private readonly closedGenerations = new Set<string>();
  private constructionAmbiguous = false;
  constructor(
    secret: string, callback: Callback, factory: SocketFactory = defaultSocket,
    logoutTimeoutMs = DEFAULT_LOGOUT_TIMEOUT_MS, journal?: CommandJournal, recovery?: Recovery,
    recoveryTimeoutMs = 10_000,
    checkGeneration?: (account:string, generation:string) => Promise<void>
  ) {
    this.secret = secret; this.callback = callback; this.factory = factory;
    this.logoutTimeoutMs = logoutTimeoutMs; this.journal = journal; this.recovery = recovery;
    this.recoveryTimeoutMs = recoveryTimeoutMs;
    this.checkGeneration = checkGeneration;
  }
  ownsJournal(journal: CommandJournal) { return this.journal === journal; }
  private generationKey(account: string, generation: string) {
    return account + ':' + generation;
  }
  private async call(s: Session, route: Parameters<Callback>[0], fields: Record<string, unknown>) {
    if (this.sessions.get(s.account) !== s) throw new Refused(409);
    return this.callback(route, {account_id: s.account, generation: s.generation, ...fields});
  }
  private require(account: string, generation: string) {
    const s = this.sessions.get(account.toLowerCase());
    if (!s || s.generation !== generation.toLowerCase()) throw new Refused(409);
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
  async start(account: string, generation: string, saved: object|null, allowed: string[], boot?: string, expires?: number, authorize?: () => Promise<void>) {
    account = account.toLowerCase(); generation = generation.toLowerCase();
    if (this.journal) return this.journal.start(account,generation,boot ?? '',
      () => this.startInner(account,generation,saved,allowed),expires,authorize);
    return this.startInner(account,generation,saved,allowed);
  }
  async recover(account: string, generation: string, boot: string, expires?: number, authorize?: () => Promise<void>) {
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    if (!this.journal || !this.recovery) throw new Refused(503);
    const admission = this.recovery;
    return this.journal.start(account,generation,boot,async () => {
      // Closing first avoids overlapping transports; an unresolved handle stays pending.
      const stopped = await this.stopInner(account,generation,false);
      if (stopped.state !== 'stopped') throw new Refused(409);
      const admissionId = randomUUID();
      // Start the local budget before sending admission. The backend persists
      // a 30-second lease before replying; a shorter budget prevents a late
      // response from reopening a generation after unlink's quiet period.
      const admissionStarted = performance.now();
      const admissionWallStarted = Date.now();
      let timer: NodeJS.Timeout | undefined;
      let value: unknown;
      try {
        value = await Promise.race([
          admission(account,generation,boot,admissionId),
          new Promise<never>((_,reject) => { timer = setTimeout(() => reject(new Refused(503)),this.recoveryTimeoutMs); })
        ]);
      } finally { if (timer) clearTimeout(timer); }
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Refused(403);
      const row = value as Record<string,unknown>;
      if (row.account_id !== account || row.generation !== generation || row.boot_id !== boot ||
          row.admission_id !== admissionId ||
          typeof row.organization_id !== 'string' || !UUID.test(row.organization_id) ||
          typeof row.owner_user_id !== 'string' || !UUID.test(row.owner_user_id) ||
          !row.auth_state || typeof row.auth_state !== 'object' || Array.isArray(row.auth_state) ||
          !Array.isArray(row.allowed_chats) || row.allowed_chats.length > 100 ||
          !row.allowed_chats.every(v => typeof v === 'string' && directJid(v) === v)) throw new Refused(403);
      if (expires !== undefined && Date.now() >= expires * 1000) throw new Refused(409);
      const elapsedWall = Date.now() - admissionWallStarted;
      if (elapsedWall < 0 || elapsedWall >= 20_000 || performance.now() - admissionStarted >= 20_000)
        throw new Refused(409);
      await this.startInner(account,generation,row.auth_state,row.allowed_chats as string[]);
    },expires,authorize);
  }
  private async startInner(account: string, generation: string, saved: object|null, allowed: string[]) {
    const key = this.generationKey(account,generation);
    if (this.constructionAmbiguous || this.revoked.has(key) || this.cleanups.has(account)) throw new Refused(409);
    const existing = this.sessions.get(account);
    if (existing) {
      if (existing.generation !== generation || !existing.socket && !existing.timer) throw new Refused(409);
      existing.allowed = new Set(allowed);
      return;
    }
    this.closedGenerations.delete(key);
    const s: Session = {
      account, generation, allowed: new Set(allowed), contacts: new Map(), admittedChats: new Map(),
      open: false, retries: 0, lastSent: 0, busy: false,
      auth: memoryAuth(saved, async auth_state => {
        try { await this.call(s,'auth-state',{auth_state}); }
        catch (error) { this.fail(s,'state_write_failed'); throw error; }
      })
    };
    this.sessions.set(account, s);
    try { this.connect(s); } catch {
      await this.stopInner(account,generation,false);
      throw new Refused(502);
    }
  }
  private fail(s: Session, reason: string) {
    if (this.sessions.get(s.account) !== s) return;
    void this.call(s,'status',{state:'error',error_code:reason}).catch(() => {});
    void this.closeFromEvent(s).catch(() => {});
  }
  private async closeFromEvent(s: Session) {
    const close = async () => {
      if (this.sessions.get(s.account) === s) await this.stopInner(s.account,s.generation,false);
    };
    if (this.journal) await this.journal.closeFromEvent(s.account,close);
    else await close();
  }
  private openSocket(s: Session): Socket {
    this.closedGenerations.delete(this.generationKey(s.account,s.generation));
    let socket: Socket;
    try { socket = this.factory(s.auth.state); }
    catch (error) {
      // A factory may allocate a transport before throwing, without returning it.
      // No subsequent closure can prove that unknown transport is gone.
      this.constructionAmbiguous = true;
      if (this.journal) process.exit(1);
      throw error;
    }
    s.socket = socket;
    return socket;
  }
  private connect(s: Session) {
    const socket = this.openSocket(s);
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
    socket.ev.on('connection.update', update => {
      // Baileys v7 uses 60 seconds for the first QR and 20 for later ones.
      // Use the shorter lifetime for every QR, starting at event delivery.
      const qrExpires = Math.floor(Date.now() / 1000) + 20;
      handle(async () => {
      if (update.qr) {
        if (!this.journal) throw new Refused(503);
        const reservation = await this.journal.reserveQr(s.account,s.generation,this.journal.boot,
          createHash('sha256').update(update.qr).digest('hex'),qrExpires);
        const fields = {state:'pairing',qr:update.qr,qr_seq:reservation.sequence,qr_expires_at:reservation.expires};
        // A retry gets a fresh signed request ID; the journal keeps the same QR sequence.
        try { await this.call(s,'status',fields); }
        catch { await this.call(s,'status',fields); }
      }
      if (update.connection === 'open') {
        if (this.journal) {
          if (!this.checkGeneration) throw new Refused(503);
          await this.checkGeneration(s.account,s.generation);
          if (!current()) return;
        }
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
          if (current()) void this.closeFromEvent(s).catch(() => {});
          return;
        }
        await s.auth.flush();
        if (!current()) return;
        // Production supplies no recovery callback; only a verified boundary may reopen.
        if (this.journal) {
          if (!this.recovery) { this.fail(s,'reconnect_failed'); return; }
          void this.recover(s.account,s.generation,this.journal.boot).catch(() => this.fail(s,'reconnect_failed'));
          return;
        }
        if (!await this.closeSessionSocket(s)) {
          if (current()) this.fail(s,'reconnect_failed');
          return;
        }
        if (this.sessions.get(s.account) !== s) return;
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
      });
    });
    const remember = (items: Partial<Contact>[]) => {
      if (!current() || !s.open) return;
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
    const key = JSON.stringify([chat,id]);
    if (s.admittedChats.has(key)) return;
    if (s.admittedChats.size >= 1000) s.admittedChats.delete(s.admittedChats.keys().next().value!);
    let settle!: (ok: boolean) => void;
    const ready = new Promise<boolean>(resolve => { settle = resolve; });
    s.admittedChats.set(key,{ready,consumed:false});
    try {
      await this.call(s,'message',{message_id:id,chat_id:chat,sender_id:chat,is_self_chat:self,from_me:fromMe,text:body});
      settle(true);
    } catch (error) { settle(false); throw error; }
  }
  contacts(account: string, generation: string) {
    return Array.from(this.require(account,generation).contacts, ([jid,name]) => ({jid,name}));
  }
  async authorizedContacts(account: string, generation: string, boot: string, expires: number,
                           authorize: () => Promise<void>) {
    if (!this.journal) throw new Refused(503);
    return this.journal.start(account.toLowerCase(),generation.toLowerCase(),boot.toLowerCase(),
      async () => this.contacts(account,generation),expires,authorize);
  }
  async send(account: string, generation: string, chat: string, text: string, replyTo: string, boot?: string, expires?: number, authorize?: () => Promise<void>, recheck?: (account:string, generation:string) => Promise<void>) {
    account = account.toLowerCase(); generation = generation.toLowerCase();
    // Reject a stale owner before waiting for a potentially stalled callback.
    if (this.journal && boot?.toLowerCase() !== this.journal.boot) throw new Refused(409);
    const s = this.require(account,generation);
    if (this.journal && !recheck) throw new Refused(503);
    if (!fitsText(text)) throw new Refused(400);
    const key = JSON.stringify([chat,replyTo]);
    const admission = s.admittedChats.get(key);
    if (!admission || !await admission.ready) throw new Refused(403);
    const check = () => {
      if (admission.consumed || s.admittedChats.get(key) !== admission) throw new Refused(403);
      if (this.sessions.get(account) !== s || !s.open || !s.socket || this.socketIsClosed(s.socket)) throw new Refused(409);
      if (!this.self(s,chat) && !s.allowed.has(chat)) throw new Refused(403);
      if (s.busy || Date.now() - s.lastSent < 1500) throw new Refused(429);
    };
    const begin = () => {
      admission.consumed = true;
      s.busy = true; s.lastSent = Date.now();
      let id: string;
      try {
        const nonce = randomBytes(12).toString('hex').toUpperCase();
        id = 'A319'+nonce+this.mac(s,nonce);
      } catch (error) {
        s.busy = false;
        return {operation:Promise.reject(error)};
      }
      let operation: Promise<string>;
      let unknownAcceptance = false;
      try {
        operation = (async () => {
          if (this.journal) await recheck!(account,generation);
          // Recheck local state after the network round trip as unlink may have
          // closed the socket while backend admission was in flight.
          if (this.sessions.get(account) !== s || !s.open || !s.socket || this.socketIsClosed(s.socket) ||
              (expires !== undefined && Date.now() >= expires * 1000) ||
              (!this.self(s,chat) && !s.allowed.has(chat))) throw new Refused(409);
          let write: Promise<unknown>;
          try {
            write = s.socket.sendMessage(chat,{text},{messageId:id});
          } catch (error) {
            // A vendor can begin a write and then throw without returning a
            // handle, so its acceptance is unknown. Keep this process fenced;
            // closure alone cannot settle that operation.
            unknownAcceptance = true;
            throw error;
          }
          await write;
          return id;
        })().finally(() => { if (!unknownAcceptance) s.busy = false; });
      } catch (error) {
        // A vendor can begin a write and then throw without returning a handle.
        // Keep this process fenced; closure alone cannot settle that operation.
        operation = Promise.reject(error);
      }
      return {operation};
    };
    // A generation-wide message digest conservatively refuses ID collisions across chats.
    // It excludes chat identifiers and remains stable when bridge secrets rotate.
    const sendKey = createHash('sha256').update(JSON.stringify([account,generation,replyTo])).digest('hex');
    const reserved = this.journal
      ? await this.journal.reserveSend(account,generation,boot ?? '',sendKey,check,begin,expires,authorize)
      : (check(),begin());
    return reserved.operation;
  }
  private logoutSession(account: string, generation: string, saved: object): Session {
    return {
      account, generation, allowed: new Set(), contacts: new Map(), admittedChats: new Map(),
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
      try { socket.ev.on('connection.update',onUpdate); }
      catch { finish(false); }
    });
    return {promise,cancel};
  }
  private transferToCleanup(s: Session, cleanups: Map<string, Cleanup>): Cleanup {
    const cleanup: Cleanup = {session:s};
    cleanups.set(s.generation,cleanup);
    this.sessions.delete(s.account);
    if (s.timer) clearTimeout(s.timer);
    s.timer = undefined;
    return cleanup;
  }
  private socketIsClosed(socket: Socket): boolean {
    return socket.ws?.isClosed === true;
  }
  private closeSocket(socket: Socket): Promise<boolean> {
    const inFlight = this.closingSockets.get(socket);
    if (inFlight) return inFlight;
    if (this.socketIsClosed(socket)) return Promise.resolve(true);
    const outcome = Promise.resolve().then(() => this.waitForSocketClose(socket))
      .finally(() => this.closingSockets.delete(socket));
    this.closingSockets.set(socket,outcome);
    return outcome;
  }
  private waitForSocketClose(socket: Socket): Promise<boolean> {
    if (this.socketIsClosed(socket)) return Promise.resolve(true);
    const ws = socket.ws;
    return new Promise<boolean>(resolve => {
      let settled = false;
      let timeout: NodeJS.Timeout | undefined;
      const finish = (closed: boolean) => {
        if (settled) return;
        settled = true;
        if (timeout) clearTimeout(timeout);
        ws?.off('close',onClose);
        resolve(closed);
      };
      const onClose = () => { if (this.socketIsClosed(socket)) finish(true); };
      timeout = setTimeout(() => finish(this.socketIsClosed(socket)),this.logoutTimeoutMs);
      const end = async () => {
        // end() removes transport close listeners synchronously. Attach the
        // observer after invoking it, while its asynchronous work is in flight.
        const ending = (async () => socket.end(undefined))();
        try {
          ws?.on('close',onClose);
          onClose();
        } finally {
          await ending.catch(() => {});
        }
        // Baileys end() can become a no-op after its first call, including after
        // a failure before it closes the transport.
        if (!settled && ws && !ws.isClosed && !ws.isClosing) await ws.close();
      };
      void end().then(() => {
        if (this.socketIsClosed(socket)) finish(true);
      },() => finish(this.socketIsClosed(socket)));
    });
  }
  private async closeSessionSocket(s: Session): Promise<boolean> {
    const socket = s.socket;
    if (socket && !await this.closeSocket(socket)) return false;
    if (socket) this.closedGenerations.add(this.generationKey(s.account,s.generation));
    s.open = false;
    s.socket = undefined;
    return true;
  }
  private async closeCleanup(cleanup: Cleanup): Promise<boolean> {
    cleanup.closing = true;
    const s = cleanup.session;
    if (s && !await this.closeSessionSocket(s)) return false;
    // The socket may be closed while a vendor write remains unresolved.
    if (s?.busy) return false;
    cleanup.session = undefined;
    return true;
  }
  private async attemptLogout(cleanup: Cleanup): Promise<StopOutcome> {
    const s = cleanup.session;
    if (!s) return {state:'pending',request_sent:false};
    const jid = s.auth.state.creds.me?.id;
    if (cleanup.closing || !directJid(jid) || (!s.socket && this.journal)) {
      await this.closeCleanup(cleanup);
      return {state:'pending',request_sent:false};
    }
    let socket: Socket;
    try {
      socket = s.socket ?? this.openSocket(s);
    } catch {
      await this.closeCleanup(cleanup);
      return {state:'pending',request_sent:false};
    }
    if (this.socketIsClosed(socket)) {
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
          if (this.socketIsClosed(socket)) return false;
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
  async stop(account: string, generation: string, logout: boolean, saved?: object|null, boot?: string, expires?: number, authorize?: () => Promise<void>): Promise<StopOutcome> {
    account = account.toLowerCase(); generation = generation.toLowerCase();
    if (logout && this.journal) return this.journal.revoke(account,generation,boot ?? '',
      () => this.stopInner(account,generation,logout,saved),expires,authorize);
    if (this.journal) return this.journal.closeFromEvent(account,
      () => this.stopInner(account,generation,false,saved));
    return this.stopInner(account,generation,logout,saved);
  }
  async localRevocationProof(account: string, generation: string, boot: string, expires?: number, authorize?: () => Promise<void>): Promise<LocalProof | undefined> {
    if (!this.journal || this.constructionAmbiguous) return;
    account = account.toLowerCase(); generation = generation.toLowerCase(); boot = boot.toLowerCase();
    return this.journal.revoke(account,generation,boot,async () => {
      await this.stopInner(account,generation,false);
      if (this.sessions.get(account)?.generation === generation ||
          this.cleanups.get(account)?.has(generation) ||
          !this.closedGenerations.has(this.generationKey(account,generation))) return;
      return {account_id:account,generation,boot_id:boot,revocation:'fsynced',closure:'tracked_closed'};
    },expires,authorize);
  }
  private async stopInner(account: string, generation: string, logout: boolean, saved?: object|null): Promise<StopOutcome> {
    if (logout) this.revoked.add(this.generationKey(account,generation));
    const active = this.sessions.get(account);
    const existing = this.cleanups.get(account);
    if (!logout && active?.generation !== generation && !existing?.has(generation)) return {state:'stopped'};
    const cleanups = existing ?? new Map<string, Cleanup>();
    if (!existing) this.cleanups.set(account,cleanups);

    let cleanup = cleanups.get(generation);
    if (!cleanup) {
      if (active?.generation === generation) cleanup = this.transferToCleanup(active,cleanups);
      else {
        cleanup = {};
        cleanups.set(generation,cleanup);
      }
    }
    const inFlight = cleanup.inFlight;
    if (inFlight) {
      const outcome = await inFlight.outcome;
      if (inFlight.logout === logout) return outcome;
      if (!logout && !cleanup.session) return {state:'stopped'};
      return {state:'pending',request_sent:false};
    }
    const target = cleanup;
    const outcome = Promise.resolve().then(async (): Promise<StopOutcome> => {
      if (logout) {
        if (!target.session && saved && !this.journal && !active && cleanups.size === 1) {
          try { target.session = this.logoutSession(account,generation,saved); }
          catch { return {state:'pending',request_sent:false}; }
        }
        return this.attemptLogout(target);
      }
      if (!await this.closeCleanup(target)) return {state:'pending',request_sent:false};
      return {state:'stopped'};
    });
    target.inFlight = {logout,outcome};
    try {
      return await outcome;
    } finally {
      target.inFlight = undefined;
      if (!target.session) {
        cleanups.delete(generation);
        if (!cleanups.size) this.cleanups.delete(account);
      }
    }
  }
}
