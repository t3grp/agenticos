// SPDX-License-Identifier: GPL-3.0-only
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import makeWASocket, { DisconnectReason } from 'baileys';
import type { AuthenticationState, Contact, WAMessage } from 'baileys';
import { memoryAuth } from './auth.ts';

export class Refused extends Error {
  status: number;
  constructor(status: number) { super('bridge_request_refused'); this.status = status; }
}
const silent = {
  level: 'silent', child() { return this; },
  trace() {}, debug() {}, info() {}, warn() {}, error() {}
};
export const defaultSocket = (auth: AuthenticationState) => makeWASocket({
  auth, logger: silent, emitOwnEvents: false, markOnlineOnConnect: false,
  syncFullHistory: false, shouldSyncHistoryMessage: () => false,
  getMessage: async () => undefined
});
type Socket = Pick<ReturnType<typeof defaultSocket>, 'ev'|'user'|'sendMessage'|'logout'|'end'>;
type SocketFactory = (state: AuthenticationState) => Socket;
type Callback = (route: 'auth-state'|'status'|'message', body: Record<string, unknown>) => Promise<void>;
type Session = {
  account: string; generation: string; allowed: Set<string>; admittedChats: Set<string>;
  contacts: Map<string, string>; auth: ReturnType<typeof memoryAuth>;
  socket?: Socket; open: boolean; retries: number; timer?: NodeJS.Timeout;
  lastSent: number; busy: boolean;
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
  constructor(secret: string, callback: Callback, factory: SocketFactory = defaultSocket) {
    this.secret = secret; this.callback = callback; this.factory = factory;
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
  async start(account: string, generation: string, saved: object|null, allowed: string[]) {
    const existing = this.sessions.get(account);
    if (existing) {
      if (existing.generation !== generation || !existing.socket && !existing.timer) throw new Refused(409);
      existing.allowed = new Set(allowed);
      return;
    }
    const s: Session = {
      account, generation, allowed: new Set(allowed), contacts: new Map(), admittedChats: new Set(),
      open: false, retries: 0, lastSent: 0, busy: false,
      auth: memoryAuth(saved, async auth_state => {
        try { await this.call(s,'auth-state',{auth_state}); }
        catch (error) { this.fail(s,'state_write_failed'); throw error; }
      })
    };
    this.sessions.set(account, s);
    try { this.connect(s); } catch { this.sessions.delete(account); throw new Refused(502); }
  }
  private fail(s: Session, reason: string) {
    if (this.sessions.get(s.account) !== s) return;
    void this.call(s,'status',{state:'error',error_code:reason}).catch(() => {});
    this.sessions.delete(s.account);
    if (s.timer) clearTimeout(s.timer);
    s.socket?.end(undefined);
  }
  private connect(s: Session) {
    const socket = this.factory(s.auth.state);
    s.socket = socket;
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
          this.sessions.delete(s.account);
          return;
        }
        await s.auth.flush();
        if (!current()) return;
        s.socket = undefined;
        s.timer = setTimeout(() => {
          if (this.sessions.get(s.account) !== s) return;
          s.timer = undefined;
          try { this.connect(s); } catch { this.fail(s,'reconnect_failed'); }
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
  async stop(account: string, generation: string, logout: boolean) {
    const s = this.sessions.get(account);
    if (!s) {
      if (logout) throw new Refused(409);
      return;
    }
    if (s.generation !== generation) throw new Refused(409);
    this.sessions.delete(account);
    if (s.timer) clearTimeout(s.timer);
    try {
      if (logout) {
        if (!s.socket) throw new Refused(409);
        await s.socket.logout();
      }
    }
    finally { s.socket?.end(undefined); }
  }
}
