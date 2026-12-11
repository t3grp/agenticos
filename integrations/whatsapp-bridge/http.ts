// SPDX-License-Identifier: GPL-3.0-only
import { createHash, createHmac, randomUUID } from 'node:crypto';
import { createServer } from 'node:http';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { Bridge, directJid, fitsText, Refused } from './bridge.ts';
import { CommandJournal, JournalError } from './command_journal.ts';
import { privateTransport } from './private_transport.ts';

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
const MAX_STATE = 4 * 1024 * 1024;
type Fields = Record<string, unknown>;
function record(obj: unknown): obj is Fields {
  return obj !== null && typeof obj === 'object' && !Array.isArray(obj);
}
function uuid(value: unknown): string {
  if (typeof value !== 'string' || value.length !== 36 || !UUID.test(value)) throw new Refused(400);
  return value.toLowerCase();
}
function allowed(value: unknown): string[] {
  if (!Array.isArray(value) || value.length > 100 ||
      !value.every(jid => typeof jid === 'string' && directJid(jid) === jid)) throw new Refused(400);
  return value;
}
async function start(bridge: Bridge, account: string, data: Fields, enabled = false, expires?: number, authorize?: () => Promise<void>) {
  if (data.auth_state != null && !record(data.auth_state)) throw new Refused(400);
  const generation = uuid(data.generation);
  const chats = allowed(data.allowed_chats);
  if (!enabled) throw new Refused(503);
  await bridge.start(account,generation,(data.auth_state as object|null) ?? null,chats,uuid(data.boot_id),expires,authorize);
}
async function payload(req: IncomingMessage, limit: number): Promise<{data:Fields; raw:Buffer}> {
  if (req.headers['content-type']?.split(';')[0] !== 'application/json') throw new Refused(415);
  if (Number(req.headers['content-length'] || 0) > limit) throw new Refused(413);
  const chunks: Buffer[] = [];
  let length = 0;
  for await (const chunk of req) {
    length += chunk.length;
    if (length > limit) throw new Refused(413);
    chunks.push(chunk);
  }
  let value: unknown;
  const raw = Buffer.concat(chunks);
  try { value = JSON.parse(raw.toString('utf8')); } catch { throw new Refused(400); }
  if (!record(value)) throw new Refused(400);
  return {data:value,raw};
}
function reply(res: ServerResponse, status: number, obj: object) {
  res.writeHead(status, {'Content-Type':'application/json','Cache-Control':'no-store'});
  res.end(JSON.stringify(obj));
}

export function controlServer(bridge: Bridge, secret: string, journal?: CommandJournal, startEnabled = false, recoveryEnabled = false, authorize?: (req:IncomingMessage, path:string, raw:Buffer, account:string, generation:string) => Promise<void>, recheck?: (account:string, generation:string) => Promise<void>) {
  if (Buffer.byteLength(secret) < 32) throw new Refused(503);
  return createServer({requestTimeout:20_000, headersTimeout:10_000},async (req,res) => {
    try {
      const controlAuthorize = authorize;
      if (!controlAuthorize || !journal || !bridge.ownsJournal(journal)) throw new Refused(503);
      const url = new URL(req.url ?? '/', 'http://localhost');
      if (url.pathname === '/internal/v1/boot' && req.method === 'GET') {
        const zero = '00000000-0000-0000-0000-000000000000';
        if (url.search) throw new Refused(400);
        await controlAuthorize(req,url.pathname,Buffer.alloc(0),zero,zero);
        return reply(res,200,{boot_id:journal.boot});
      }
      const route = /^\/internal\/v1\/accounts\/([^/]+)\/(start|stop|send|contacts|recover)$/.exec(url.pathname);
      if (!route) throw new Refused(404);
      const account = uuid(route[1]);
      const op = route[2];
      if (op === 'contacts') {
        if (req.method !== 'GET' || Array.from(url.searchParams.keys()).sort().join(',') !== 'boot_id,generation')
          throw new Refused(400);
        const generation = uuid(url.searchParams.get('generation'));
        const boot = uuid(url.searchParams.get('boot_id'));
        if (boot !== journal.boot) throw new Refused(409);
        const expires = Number(req.headers['x-bridge-expires']);
        if (!Number.isSafeInteger(expires) || Date.now() >= expires * 1000) throw new Refused(409);
        const contacts = await bridge.authorizedContacts(account,generation,boot,expires,
          () => controlAuthorize(req,url.pathname,Buffer.alloc(0),account,generation));
        return reply(res,200,{contacts});
      }
      if (req.method !== 'POST') throw new Refused(405);
      if (url.search) throw new Refused(400);
      const {data,raw} = await payload(req, op === 'start' || op === 'stop' ? MAX_STATE : 32_768);
      const generation = uuid(data.generation);
      if (uuid(data.boot_id) !== journal.boot) throw new Refused(409);
      const admit = () => controlAuthorize(req,url.pathname,raw,account,generation);
      const expires = Number(req.headers['x-bridge-expires']);
      if (!Number.isSafeInteger(expires) || Date.now() >= expires * 1000) throw new Refused(409);
      if (op === 'start') {
        // Validate input before the source-level activation gate.
        if (data.auth_state != null && !record(data.auth_state)) throw new Refused(400);
        allowed(data.allowed_chats);
        if (!journal || !bridge.ownsJournal(journal)) throw new Refused(503);
        const boot = uuid(data.boot_id);
        if (boot !== journal.boot) throw new Refused(409);
        await start(bridge,account,data,startEnabled,expires,admit);
      }
      if (op === 'recover') {
        if (!recoveryEnabled || !journal || !bridge.ownsJournal(journal)) throw new Refused(503);
        await bridge.recover(account,generation,uuid(data.boot_id),expires,admit);
      }
      if (op === 'stop') {
        if (typeof data.logout !== 'boolean') throw new Refused(400);
        const saved = data.auth_state;
        if (saved != null && !record(saved)) throw new Refused(400);
        if (!journal || !bridge.ownsJournal(journal) || !data.logout) throw new Refused(503);
        const boot = uuid(data.boot_id);
        if (data.local_proof === true) {
          const proof = await bridge.localRevocationProof(account,generation,boot,expires,admit);
          return reply(res,proof ? 200 : 202,proof ?? {state:'pending'});
        }
        if (data.local_proof !== undefined && data.local_proof !== false) throw new Refused(400);
        const outcome = await bridge.stop(account,generation,data.logout,saved,boot,expires,admit);
        return reply(res,outcome.state === 'pending' ? 202 : 200,outcome);
      }
      if (op === 'send') {
        if (!journal || !bridge.ownsJournal(journal) || uuid(data.boot_id) !== journal.boot) throw new Refused(409);
        const chat = directJid(data.chat_id);
        if (!chat || chat !== data.chat_id || !fitsText(data.text) ||
            typeof data.reply_to_message_id !== 'string' || data.reply_to_message_id.length < 1 ||
            data.reply_to_message_id.length > 200) throw new Refused(400);
        return reply(res,200,{message_id:await bridge.send(account,generation,chat,data.text,data.reply_to_message_id,uuid(data.boot_id),expires,admit,recheck)});
      }
      reply(res,200,{ok:true});
    } catch (error) {
      // Vendor and validation errors can carry decrypted messages or credentials.
      reply(res,error instanceof Refused ? error.status : error instanceof JournalError ? 409 : 502,{error:'request_failed'});
    }
  });
}

export function backendClient(origin: string, secret: string, boot?: string, controlSecret?: string) {
  const url = new URL(origin);
  if (!['http:','https:'].includes(url.protocol) || url.username || url.password ||
      url.search || url.hash) throw new Error('invalid_backend_url');
  const root = new URL('/api/v1/channels/whatsapp-personal/bridge/',url);
  const privateFetch = privateTransport(url);
  const signedHeaders = (method: string, target: URL, body: string, account: string, generation: string, signingSecret: string = secret) => {
    const currentBoot = uuid(boot); const requestId = randomUUID();
    const expires = String(Math.floor(Date.now() / 1000) + 30);
    const canonical = ['whatsapp-bridge-v1', method, target.pathname,
      createHash('sha256').update(body).digest('hex'), expires, currentBoot,
      account, generation, requestId].join('\n');
    return {'content-type':'application/json', 'x-bridge-request-id':requestId,
      'x-bridge-boot-id':currentBoot, 'x-bridge-account-id':account,
      'x-bridge-generation':generation, 'x-bridge-expires':expires,
      'x-bridge-signature':createHmac('sha256',signingSecret).update(canonical).digest('hex')};
  };
  return {
    async recheckGeneration(account: string, generation: string) {
      // Use a fresh one-use signed control envelope: replaying the original
      // request would be refused by the backend's durable receipt fence.
      // The inner envelope is a control-direction request, so it is signed
      // with the control secret; only the outer authorize-control call is a
      // callback. Without the control secret this cannot be synthesized.
      if (!controlSecret) throw new Refused(503);
      const path = `/internal/v1/accounts/${uuid(account)}/send`;
      const body = '{}';
      const innerUrl = new URL(path,url);
      const inner = signedHeaders('POST',innerUrl,body,account,generation,controlSecret);
      const target = new URL('authorize-control',root);
      const encoded = JSON.stringify({account_id:account,generation,boot_id:uuid(boot),method:'POST',
        path,body_digest:createHash('sha256').update(body).digest('hex'),
        request_id:inner['x-bridge-request-id'],request_boot:inner['x-bridge-boot-id'],
        expires:Number(inner['x-bridge-expires']),signature:inner['x-bridge-signature'],
        operation_id:null,owner_epoch:null,local_proof:false});
      const response = await privateFetch(target,{method:'POST',
        headers:signedHeaders('POST',target,encoded,account,generation),body:encoded,
        signal:AbortSignal.timeout(10_000)});
      await response.body?.cancel();
      if (!response.ok) throw new Refused(403);
    },
    async registerOwner() {
      const zero = '00000000-0000-0000-0000-000000000000';
      const epochUrl = new URL('owner-epoch',root);
      const epochReply = await privateFetch(epochUrl, {headers:signedHeaders('GET',epochUrl,'',zero,zero),
        signal:AbortSignal.timeout(10_000)});
      if (!epochReply.ok) { await epochReply.body?.cancel(); throw new Error('ownership_unavailable'); }
      if (!epochReply.body) throw new Error('ownership_unavailable');
      const reader = epochReply.body.getReader(); const chunks: Uint8Array[] = []; let size = 0;
      for (;;) {
        const part = await reader.read(); if (part.done) break;
        size += part.value.length;
        if (size > 8192) { await reader.cancel(); throw new Error('ownership_unavailable'); }
        chunks.push(part.value);
      }
      const result: unknown = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (!record(result) || typeof result.epoch !== 'number' || !Number.isSafeInteger(result.epoch) || result.epoch < 0)
        throw new Error('ownership_unavailable');
      const target = new URL('register-owner',root);
      const encoded = JSON.stringify({account_id:zero,generation:zero,boot_id:uuid(boot),expected_epoch:result.epoch});
      const registered = await privateFetch(target,{method:'POST',headers:signedHeaders('POST',target,encoded,zero,zero),
        body:encoded,signal:AbortSignal.timeout(10_000)});
      await registered.body?.cancel();
      if (!registered.ok) throw new Error('ownership_unavailable');
    },
    async authorizeControl(req:IncomingMessage, path:string, raw:Buffer, account:string, generation:string) {
      const header = (name:string) => { const value=req.headers[name]; if (typeof value !== 'string') throw new Refused(401); return value; };
      if (uuid(header('x-bridge-account-id')) !== account || uuid(header('x-bridge-generation')) !== generation)
        throw new Refused(401);
      const target = new URL('authorize-control',root);
      const control = raw.length ? JSON.parse(raw.toString('utf8')) : {};
      const body = JSON.stringify({account_id:account,generation,boot_id:uuid(boot),method:req.method,
        path,body_digest:createHash('sha256').update(raw).digest('hex'),
        request_id:uuid(header('x-bridge-request-id')),request_boot:uuid(header('x-bridge-boot-id')),
        expires:Number(header('x-bridge-expires')),signature:header('x-bridge-signature'),
        operation_id:control.operation_id ?? null,owner_epoch:control.owner_epoch ?? null,
        local_proof:control.local_proof === true});
      const response = await privateFetch(target,{method:'POST',headers:signedHeaders('POST',target,body,account,generation),
        body,signal:AbortSignal.timeout(10_000)});
      await response.body?.cancel();
      if (!response.ok) throw new Refused(401);
    },
    async callback(route: 'auth-state'|'status'|'message', body: Fields) {
      const encoded = JSON.stringify(body);
      if (Buffer.byteLength(encoded) > MAX_STATE) throw new Error('callback_too_large');
      const target = new URL(route,root);
      const headers = signedHeaders('POST',target,encoded,uuid(body.account_id),uuid(body.generation));
      const response = await privateFetch(target,{
        method:'POST',headers,body:encoded,signal:AbortSignal.timeout(10_000)
      });
      await response.body?.cancel();
      if (!response.ok) throw new Error('callback_refused');
    },
    async recovery(account: string, generation: string, boot: string, admissionId: string): Promise<unknown> {
      const target = new URL('recovery-admission',root);
      const encoded = JSON.stringify({account_id:account,generation,boot_id:boot,admission_id:admissionId});
      const headers = signedHeaders('POST',target,encoded,uuid(account),uuid(generation));
      const response = await privateFetch(target, {
        method:'POST', headers, body:encoded,
         signal:AbortSignal.timeout(10_000)
      });
      if (!response.ok || !response.body) { await response.body?.cancel(); throw new Error('recovery_refused'); }
      const reader = response.body.getReader(); const chunks: Uint8Array[] = []; let size = 0;
      for (;;) {
        const part = await reader.read(); if (part.done) break;
        size += part.value.length;
        if (size > MAX_STATE) { await reader.cancel(); throw new Error('recovery_too_large'); }
        chunks.push(part.value);
      }
      return JSON.parse(Buffer.concat(chunks).toString('utf8'));
    },
    async reconcile(bridge: Bridge, boot?: string, recoveryEnabled = false) {
      const recoveryBoot = recoveryEnabled ? uuid(boot) : undefined;
      const target = new URL(recoveryEnabled ? 'recovery-candidates' : 'sessions',root);
      const zero = '00000000-0000-0000-0000-000000000000';
      const headers = signedHeaders('GET',target,'',zero,zero);
      const response = await privateFetch(target,{
        headers,signal:AbortSignal.timeout(15_000)
      });
      if (!response.ok || !response.body) throw new Error('reconcile_refused');
      const reader = response.body.getReader();
      const chunks: Uint8Array[] = [];
      let size = 0;
      for (;;) {
        const part = await reader.read();
        if (part.done) break;
        size += part.value.length;
        if (size > 64 * 1024 * 1024) { await reader.cancel(); throw new Error('reconcile_too_large'); }
        chunks.push(part.value);
      }
      const data: unknown = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (!record(data) || !Array.isArray(data.accounts)) throw new Error('invalid_sessions');
      let recovered=0; let refused=0;
      for (const row of data.accounts) {
        if (!record(row)) throw new Error('invalid_session');
        if (recoveryEnabled) {
          try { await bridge.recover(uuid(row.account_id),uuid(row.generation),recoveryBoot!); recovered++; }
          catch { refused++; }
        } else await start(bridge,uuid(row.account_id),row);
      }
      return {recovered,refused};
    }
  };
}
