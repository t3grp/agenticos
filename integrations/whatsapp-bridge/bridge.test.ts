// SPDX-License-Identifier: GPL-3.0-only
import assert from 'node:assert/strict';
import { EventEmitter, once } from 'node:events';
import test from 'node:test';
import { setImmediate as tick } from 'node:timers/promises';
import { BufferJSON, DisconnectReason, initAuthCreds } from 'baileys';
import { Bridge, Refused } from './bridge.ts';
import type { defaultSocket } from './bridge.ts';
import { backendClient, controlServer } from './http.ts';
import { createServer } from 'node:http';
import { createServer as createTlsServer } from 'node:https';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { CommandJournal } from './command_journal.ts';
import { createHash, createHmac, randomUUID, timingSafeEqual } from 'node:crypto';
import type { IncomingMessage } from 'node:http';

const account = '00000000-0000-4000-8000-000000000001';
const generation = '00000000-0000-4000-8000-000000000002';
const other = '00000000-0000-4000-8000-000000000003';
const owner = '1@s.whatsapp.net';
const peer = '2@s.whatsapp.net';
const auth = 'synthetic-only-bridge-test-credential';

// Test-only verifier: production reserves IDs in PostgreSQL through the
// mutually authenticated backend, never in this process-local set.
function syntheticControl() {
  const seen = new Set<string>();
  const authorize = async (req:IncomingMessage, path:string, raw:Buffer, accountId:string, gen:string) => {
    const header = (name:string) => {
      const value = req.headers[name];
      if (typeof value !== 'string') throw new Refused(401);
      return value;
    };
    const id = header('x-bridge-request-id');
    const boot = header('x-bridge-boot-id');
    const expires = header('x-bridge-expires');
    const signature = header('x-bridge-signature');
    const canonical = ['whatsapp-bridge-v1',req.method,path,createHash('sha256').update(raw).digest('hex'),
      expires,boot,accountId,gen,id].join('\n');
    const expected = createHmac('sha256',auth).update(canonical).digest('hex');
    const requestBoot = raw.length ? JSON.parse(raw.toString('utf8')).boot_id :
      new URL(req.url ?? '/', 'http://localhost').searchParams.get('boot_id');
    if (header('x-bridge-account-id') !== accountId || header('x-bridge-generation') !== gen ||
        (requestBoot !== null && requestBoot !== boot) ||
        !/^\d+$/.test(expires) || Date.now() >= Number(expires) * 1000 || seen.has(id) ||
        !/^[0-9a-f]{64}$/.test(signature) ||
        !timingSafeEqual(Buffer.from(signature),Buffer.from(expected))) throw new Refused(401);
    seen.add(id);
  };
  const headers = (method:string, path:string, body:string, boot:string, accountId = account, gen = generation) => {
    const id = randomUUID(); const expires = String(Math.floor(Date.now()/1000)+30);
    const canonical = ['whatsapp-bridge-v1',method,path,createHash('sha256').update(body).digest('hex'),
      expires,boot,accountId,gen,id].join('\n');
    return {'content-type':'application/json','x-bridge-request-id':id,'x-bridge-boot-id':boot,
      'x-bridge-account-id':accountId,'x-bridge-generation':gen,'x-bridge-expires':expires,
      'x-bridge-signature':createHmac('sha256',auth).update(canonical).digest('hex')};
  };
  return {authorize,headers};
}

// Certificates exist only in the temporary synthetic fixture directory.
function syntheticTls(dir:string) {
  const file = (name:string) => join(dir,name);
  const openssl = (...args:string[]) => execFileSync('openssl',args,{stdio:'ignore'});
  openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout',file('ca.key'),'-out',file('ca.crt'),
    '-days','1','-subj','/CN=synthetic-test-ca');
  for (const role of ['server','client']) {
    openssl('req','-newkey','rsa:2048','-nodes','-keyout',file(`${role}.key`),'-out',file(`${role}.csr`),
      '-subj',`/CN=synthetic-${role}`);
    writeFileSync(file(`${role}.ext`),role === 'server' ? 'subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n' : 'extendedKeyUsage=clientAuth\n');
    openssl('x509','-req','-in',file(`${role}.csr`),'-CA',file('ca.crt'),'-CAkey',file('ca.key'),
      '-CAcreateserial','-out',file(`${role}.crt`),'-days','1','-extfile',file(`${role}.ext`));
  }
  return {file};
}

function transportFor(ev: EventEmitter) {
  const ws = Object.assign(new EventEmitter(), {isClosed:false, isClosing:false, close() {}});
  ev.on('connection.update', update => {
    if (update.connection !== 'close') return;
    ws.isClosed = true;
    ws.emit('close');
  });
  return ws;
}

function fixture(logoutAttempt: () => Promise<void> = async () => {}, journal?: CommandJournal, secret = auth,
  checkGeneration?: (account:string, generation:string) => Promise<void>) {
  const ev = new EventEmitter();
  const calls: {route:string; body: Record<string,unknown>}[] = [];
  let logoutCalled = false;
  let socketCount = 0;
  const bridge = new Bridge(secret, async (route,body) => { calls.push({route,body}); },
    state => {
      state.creds.me = {id:owner,name:'synthetic test device'};
      const firstSocket = socketCount++ === 0;
      const socketEv = firstSocket ? ev : new EventEmitter();
      if (!firstSocket) {
        queueMicrotask(() => socketEv.emit('connection.update',{connection:'open'}));
      }
      const socket = {
        ev:socketEv, ws:transportFor(socketEv), user: {id: owner},
        async logout() { await logoutAttempt(); logoutCalled = true; },
        end() { socketEv.emit('connection.update',{connection:'close'}); },
        async sendMessage() { return {}; }
      };
      return socket as unknown as ReturnType<typeof defaultSocket>;
    }, undefined, journal, undefined, undefined, checkGeneration);
  function inbound(chat: string, fromMe: boolean, id: string, type = 'notify') {
    ev.emit('messages.upsert',{type,messages:[{key:{remoteJid:chat,fromMe,id},message:{conversation:'hello'}}]});
  }
  return {bridge,ev,calls,inbound,logoutCalled:() => logoutCalled};
}
test('socket admits live text from self and selected peers and fences logout and echoes', async () => {
  const {bridge,ev,calls,inbound,logoutCalled} = fixture();
  await bridge.start(account,generation,null,[peer]);
  ev.emit('connection.update',{connection:'open'});
  await tick();
  await assert.rejects(bridge.send(account,generation,peer,'unsolicited','none'));
  inbound('3@s.whatsapp.net',false,'other');
  inbound('1@g.us',false,'group');
  inbound(owner,true,'history','append');
  inbound(peer,true,'outgoing');
  inbound(owner,true,'self');
  inbound(peer,false,'peer');
  await tick();
  assert.deepEqual(calls.filter(c=>c.route==='message').map(c=>c.body.message_id),['self','peer']);
  const id = await bridge.send(account,generation,owner,'reply','self');
  inbound(owner,true,id);
  await tick();
  assert.equal(calls.filter(c=>c.route==='message').length,2);
  await assert.rejects(bridge.send(account,generation,owner,'too fast','self'));
  await assert.rejects(bridge.send(account,generation,peer,'too fast','peer'),
    (error: unknown) => error instanceof Error && 'status' in error && error.status === 429);
  assert.deepEqual(await bridge.stop(account,other,true),{state:'pending',request_sent:false});
  assert.equal(bridge.sessions.get(account)?.generation,generation);
  assert.deepEqual(await bridge.stop(account,generation,true),{state:'pending',request_sent:true});
  assert.ok(logoutCalled());
  inbound(owner,true,'late');
  await tick();
  assert.equal(calls.filter(c=>c.route==='message').length,2);
});
test('auth state is stored before an admitted inbound message reaches the backend', async () => {
  const {bridge,ev,calls,inbound} = fixture();
  await bridge.start(account,generation,null,[peer]);
  ev.emit('connection.update',{connection:'open'});
  await tick();
  calls.length = 0;

  ev.emit('creds.update',{registrationId:17});
  inbound(peer,false,'persist-before-message');
  await tick();

  const stateIndex = calls.findIndex(call => call.route === 'auth-state');
  const messageIndex = calls.findIndex(call => call.route === 'message');
  assert.ok(stateIndex >= 0);
  assert.ok(messageIndex > stateIndex);
});
test('HTTP controls reject unauthenticated callers and stale generations', async t => {
  const dir = mkdtempSync(join(tmpdir(),'wa-control-test-')); const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path); const control = syntheticControl();
  const {bridge} = fixture(undefined,journal);
  await bridge.start(account,generation,null,[],journal.boot);
  const server = controlServer(bridge,auth,journal,false,false,control.authorize).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => { server.close(); journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const pathName = `/internal/v1/accounts/${account}/contacts`;
  const url = `http://127.0.0.1:${address.port}${pathName}`;
  const query = (gen:string) => `?generation=${gen}&boot_id=${journal.boot}`;
  const invalid = {...control.headers('GET',pathName,'',journal.boot), 'x-bridge-signature':'0'.repeat(64)};
  assert.equal((await fetch(url+query(generation),{headers:invalid})).status,401);
  assert.equal((await fetch(url+query(other),{headers:control.headers('GET',pathName,'',journal.boot,account,other)})).status,409);
  const signed = control.headers('GET',pathName,'',journal.boot);
  assert.deepEqual(await (await fetch(url+query(generation),{headers:signed})).json(),{contacts:[]});
  assert.equal((await fetch(url+query(generation),{headers:signed})).status,401);
});
test('HTTP stop reports an absent session as pending instead of confirming logout', async t => {
  const dir = mkdtempSync(join(tmpdir(),'wa-bridge-test-')); const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path); t.after(() => {journal.close(); rmSync(dir,{recursive:true,force:true});});
  const {bridge} = fixture(async () => {},journal);
  const control = syntheticControl();
  const server = controlServer(bridge,auth,journal,false,false,control.authorize).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => server.close());
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const pathName = `/internal/v1/accounts/${account}/stop`;
  const body = JSON.stringify({generation,logout:true,boot_id:journal.boot});
  const response = await fetch('http://127.0.0.1:'+address.port+pathName,{
      method:'POST',
      headers:control.headers('POST',pathName,body,journal.boot),
      body
    });
  assert.equal(response.status,202);
  assert.deepEqual(await response.json(),{state:'pending',request_sent:false});
});
test('HTTP rejects non-canonical device JIDs before opening a socket', async t => {
  const dir = mkdtempSync(join(tmpdir(),'wa-control-test-')); const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path); const control = syntheticControl();
  const {bridge} = fixture(undefined,journal);
  const server = controlServer(bridge,auth,journal,false,false,control.authorize).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => { server.close(); journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const pathName = `/internal/v1/accounts/${account}/start`;
  const body = JSON.stringify({generation,boot_id:journal.boot,auth_state:null,allowed_chats:['2:7@s.whatsapp.net']});
  const response = await fetch('http://127.0.0.1:'+address.port+pathName,{
      method:'POST',
      headers:control.headers('POST',pathName,body,journal.boot),
      body
    });
  assert.equal(response.status,400);
  assert.equal(bridge.sessions.size,0);
});
test('HTTP start and a stale reconciliation snapshot cannot open a socket', async t => {
  const {bridge} = fixture();
  const control = controlServer(bridge,auth).listen(0,'127.0.0.1');
  const backend = createServer((_req,res) => {
    res.writeHead(200,{'content-type':'application/json'});
    res.end(JSON.stringify({accounts:[{account_id:account,generation,auth_state:null,allowed_chats:[]}]}));
  }).listen(0,'127.0.0.1');
  await Promise.all([once(control,'listening'),once(backend,'listening')]);
  t.after(() => { control.close(); backend.close(); });
  const controlAddress = control.address();
  const backendAddress = backend.address();
  assert.ok(controlAddress && typeof controlAddress !== 'string');
  assert.ok(backendAddress && typeof backendAddress !== 'string');
  const response = await fetch(`http://127.0.0.1:${controlAddress.port}/internal/v1/accounts/${account}/start`,{
    method:'POST', headers:{authorization:'Bearer '+auth,'content-type':'application/json'},
    body:JSON.stringify({generation,auth_state:null,allowed_chats:[]})
  });
  assert.equal(response.status,503);
  await assert.rejects(async () => backendClient(`http://127.0.0.1:${backendAddress.port}`,auth).reconcile(bridge));
  assert.equal(bridge.sessions.size,0);
});
test('a contact grant is revoked immediately and scoped to one live session', async () => {
  const {bridge,ev,calls,inbound} = fixture();
  await bridge.start(account,generation,null,[peer]);
  ev.emit('connection.update',{connection:'open'});
  await tick();
  inbound(peer,false,'permitted');
  await tick();
  await bridge.start(account,generation,null,[]);
  inbound(peer,false,'withdrawn');
  await tick();
  assert.deepEqual(calls.filter(c=>c.route==='message').map(c=>c.body.message_id),['permitted']);
  await assert.rejects(bridge.send(account,generation,peer,'reply','peer'));
});
test('revoked generations cannot restart and an old stop retry leaves a later relink intact', async () => {
  let releaseLogout!: () => void;
  let startedLogout!: () => void;
  const logoutStarted = new Promise<void>(resolve => { startedLogout = resolve; });
  const logoutGate = new Promise<void>(resolve => { releaseLogout = resolve; });
  let logoutCalls = 0;
  const {bridge,ev,calls} = fixture(async () => { logoutCalls += 1; startedLogout(); await logoutGate; });
  const relinkGeneration = '00000000-0000-4000-8000-000000000004';
  await bridge.start(account,generation,null,[]);
  ev.emit('connection.update',{connection:'open'});
  await tick();
  const saved = calls.find(call => call.route === 'auth-state')?.body.auth_state;
  assert.ok(saved && typeof saved === 'object');

  const stopping = bridge.stop(account,generation,true);
  await logoutStarted;
  const duplicate = bridge.stop(account,generation,true);
  await assert.rejects(bridge.start(account,relinkGeneration,null,[]));
  releaseLogout();
  assert.deepEqual(await Promise.all([stopping,duplicate]),[
    {state:'pending',request_sent:true},{state:'pending',request_sent:true}
  ]);
  assert.equal(logoutCalls,1);
  await bridge.start(account,relinkGeneration,null,[]);

  // The first stop response may have been lost. Its retry remains scoped to
  // the old generation after the new session is active.
  assert.deepEqual(await bridge.stop(account,generation,true,saved as object),{
    state:'pending',request_sent:false
  });
  assert.equal(logoutCalls,1);
  assert.equal(bridge.sessions.get(account)?.generation,relinkGeneration);
  await assert.rejects(bridge.start(account,generation,null,[]));
});

test('a timed-out logout fences every generation of the account until its transport closes', async t => {
  const dir = mkdtempSync(join(tmpdir(),'wa-relink-test-'));
  const path = join(dir,'journal');
  writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const targetAccount = 'a0000000-0000-4000-8000-000000000001';
  const ev = new EventEmitter();
  const ws = Object.assign(new EventEmitter(), {isClosed:false, isClosing:false, close() {}});
  let sockets = 0;
  let logoutAttempts = 0;
  let closeAttempts = 0;
  const bridge = new Bridge(auth,async () => {}, state => {
    state.creds.me = {id:owner,name:'synthetic'};
    if (++sockets === 1) return {
      ev, ws, user:{id:owner},
      async logout() { logoutAttempts++; await new Promise<void>(() => {}); },
      async end() {
        ws.isClosing = true;
        ev.emit('connection.update',{connection:'close'});
        if (++closeAttempts === 2) {
          ws.isClosing = false;
          ws.isClosed = true;
          ws.emit('close');
        }
      },
      async sendMessage() { return {}; }
    } as unknown as ReturnType<typeof defaultSocket>;
    const newEvents = new EventEmitter();
    return {
      ev:newEvents, ws:transportFor(newEvents), user:{id:owner}, async logout() {},
      async end() { newEvents.emit('connection.update',{connection:'close'}); },
      async sendMessage() { return {}; }
    } as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,undefined,undefined,async () => {});
  await bridge.start(targetAccount,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'open'});
  await tick();
  assert.deepEqual(await bridge.stop(targetAccount,generation,true,null,journal.boot),{
    state:'pending',request_sent:false
  });
  assert.equal(ws.isClosed,false);
  await assert.rejects(bridge.start(targetAccount,other,null,[],journal.boot));
  await assert.rejects(bridge.start(targetAccount.toUpperCase(),other,null,[],journal.boot));
  assert.equal(sockets,1);
  await bridge.start(account,other,null,[],journal.boot);
  assert.deepEqual(await bridge.stop(targetAccount,generation,true,null,journal.boot),{
    state:'pending',request_sent:false
  });
  assert.equal(closeAttempts,2);
  assert.equal(logoutAttempts,1);
  assert.equal(ws.isClosed,true);
  assert.equal(sockets,2);
  await assert.rejects(bridge.start(targetAccount,generation,null,[],journal.boot));
  await assert.rejects(bridge.start(targetAccount,other,null,[],generation));
  await bridge.start(targetAccount,other,null,[],journal.boot);
  assert.equal(sockets,3);
  assert.equal(bridge.sessions.get(targetAccount)?.generation,other);
});
test('a fresh bridge retries logout from saved auth and never confirms an offline attempt', async () => {
  const source = fixture();
  await source.bridge.start(account,generation,null,[]);
  source.ev.emit('connection.update',{connection:'open'});
  await tick();
  const saved = source.calls.find(call => call.route === 'auth-state')?.body.auth_state;
  assert.ok(saved && typeof saved === 'object');

  let attempts = 0;
  const factory = (() => {
    const ev = new EventEmitter();
    queueMicrotask(() => ev.emit('connection.update',{connection:'open'}));
    return {
      ev, ws:transportFor(ev), user: {id:owner},
      async logout() {
        attempts += 1;
        if (attempts === 1) throw new Error('offline');
      },
      end() { ev.emit('connection.update',{connection:'close'}); },
      async sendMessage() { return {}; }
    };
  }) as unknown as typeof defaultSocket;
  const restarted = new Bridge(auth,async () => {},factory);
  assert.deepEqual(await restarted.stop(account,generation,true,saved as object),{
    state:'pending',request_sent:false
  });
  assert.equal(restarted.sessions.size,0);
  assert.deepEqual(await restarted.stop(account,generation,true,saved as object),{
    state:'pending',request_sent:true
  });
  assert.deepEqual(await restarted.stop(account,generation,true,saved as object),{
    state:'pending',request_sent:true
  });
  assert.equal(attempts,3);
  await assert.rejects(restarted.start(account,generation,null,[]));
});
test('a timed-out logout stays pending and a retry is still unconfirmed', async () => {
  let attempts = 0;
  const factory = ((state: Parameters<typeof defaultSocket>[0]) => {
    state.creds.me = {id:owner,name:'synthetic test device'};
    const ev = new EventEmitter();
    queueMicrotask(() => ev.emit('connection.update',{connection:'open'}));
    return {
      ev, ws:transportFor(ev), user: {id:owner},
      async logout() {
        attempts += 1;
        if (attempts === 1) return new Promise<void>(() => {});
      },
      end() { ev.emit('connection.update',{connection:'close'}); },
      async sendMessage() { return {}; }
    };
  }) as unknown as typeof defaultSocket;
  let saved: object | undefined;
  const bridge = new Bridge(auth,async (route,body) => {
    if (route === 'auth-state' && body.auth_state && typeof body.auth_state === 'object') {
      saved = body.auth_state as object;
    }
  },factory,5);
  await bridge.start(account,generation,null,[]);
  await tick();
  assert.ok(saved);
  assert.deepEqual(await bridge.stop(account,generation,true),{state:'pending',request_sent:false});
  assert.deepEqual(await bridge.stop(account,generation,true,saved),{state:'pending',request_sent:true});
  assert.equal(attempts,2);
});
test('a local logged-out error is not proof that WhatsApp removed the device', async () => {
  const {bridge} = fixture(async () => {
    throw Object.assign(new Error('already logged out'), {
      output:{statusCode:DisconnectReason.loggedOut}
    });
  });
  await bridge.start(account,generation,null,[]);
  assert.deepEqual(await bridge.stop(account,generation,true),{state:'pending',request_sent:false});
});
test('logout without a persisted device identity closes the local socket and stays pending', async () => {
  let ended = false;
  const ev = new EventEmitter();
  const factory = ((_state: Parameters<typeof defaultSocket>[0]) => ({
    ev, ws:transportFor(ev), user:{id:owner}, async logout() {}, end() { ended = true; ev.emit('connection.update',{connection:'close'}); },
    async sendMessage() { return {}; }
  })) as unknown as typeof defaultSocket;
  const bridge = new Bridge(auth,async () => {},factory);
  await bridge.start(account,generation,null,[]);
  assert.deepEqual(await bridge.stop(account,generation,true),{state:'pending',request_sent:false});
  assert.equal(ended,true);
});
test('binary auth writes commit in order and restore byte-for-byte', async () => {
  const { memoryAuth } = await import('./auth.ts');
  const snapshots: object[] = [];
  let release!: () => void;
  const first = new Promise<void>(resolve => { release = resolve; });
  const auth = memoryAuth(null,async value => {
    if (!snapshots.length) await first;
    snapshots.push(value);
  });
  const a = auth.state.keys.set({session:{'synthetic':Buffer.from([1,2])}});
  const b = auth.state.keys.set({session:{'synthetic':Buffer.from([3,4])}});
  await tick();
  assert.equal(snapshots.length,0);
  release();
  await Promise.all([a,b]);
  for (const [i,value] of snapshots.entries()) {
    const restored = memoryAuth(value,async () => {});
    const row = await restored.state.keys.get('session',['synthetic']);
    assert.deepEqual([...row.synthetic!],i === 0 ? [1,2] : [3,4]);
  }
});


test('boot-bound durable stop rejects stale commands and survives bridge restart', async t => {
  const dir = mkdtempSync(join(tmpdir(),'wa-bridge-test-')); const path = join(dir,'journal'); writeFileSync(path,'');
  t.after(() => rmSync(dir,{recursive:true,force:true}));
  const journal = new CommandJournal(path); const boot = journal.boot;
  const {bridge} = fixture(async () => {},journal);
  await bridge.start(account,generation,null,[],boot);
  const control = syntheticControl();
  const server = controlServer(bridge,auth,journal,false,false,control.authorize).listen(0,'127.0.0.1');
  await once(server,'listening'); const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const url = `http://127.0.0.1:${address.port}/internal/v1/accounts/${account}/stop`;
  const pathName = new URL(url).pathname;
  const post = (body:object, requestBoot:string) => {
    const raw = JSON.stringify(body);
    return fetch(url,{method:'POST',headers:control.headers('POST',pathName,raw,requestBoot),body:raw});
  };
  const stale = await post({generation,logout:true,boot_id:other},other);
  assert.equal(stale.status,409); assert.equal(bridge.sessions.size,1);
  const accepted = await post({generation,logout:true,boot_id:boot},boot);
  assert.equal(accepted.status,202); assert.equal(bridge.sessions.size,0);
  await new Promise<void>(resolve => server.close(() => resolve())); journal.close();
  const restarted = new CommandJournal(path);
  const fresh = fixture(async () => {},restarted).bridge;
  await assert.rejects(fresh.start(account,generation,null,[],boot));
  await assert.rejects(fresh.start(account,generation,null,[],restarted.boot));
  restarted.close();
});

test('failed socket closure remains pending and is retried on the same socket', async t => {
  const dir = mkdtempSync(join(tmpdir(),'wa-close-test-')); const path = join(dir,'journal'); writeFileSync(path,'');
  t.after(() => rmSync(dir,{recursive:true,force:true}));
  const journal = new CommandJournal(path); const ev = new EventEmitter();
  let closes = 0; let sockets = 0; let logoutRequests = 0;
  const bridge = new Bridge(auth,async () => {}, state => {
    sockets++; state.creds.me = {id:owner,name:'synthetic'};
    return {
      ev, ws:transportFor(ev), user:{id:owner},
      async logout() { logoutRequests++; },
      async end() {
        if (++closes === 1) throw new Error('close failed');
        ev.emit('connection.update',{connection:'close'});
      },
      async sendMessage() { return {}; }
    } as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,undefined,undefined,async () => {});
  await bridge.start(account,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'open'}); await tick();
  assert.deepEqual(await bridge.stop(account,generation,true,null,journal.boot),{
    state:'pending',request_sent:true
  });
  await assert.rejects(bridge.start(account,generation,null,[],journal.boot));
  assert.deepEqual(await bridge.stop(account,generation,true,null,journal.boot),{
    state:'pending',request_sent:false
  });
  assert.equal(closes,2); assert.equal(sockets,1); assert.equal(logoutRequests,1);
  journal.close();
});

test('session deletion is limited to the ownership transfer helper', () => {
  const source = readFileSync(new URL('./bridge.ts',import.meta.url),'utf8');
  const start = source.indexOf('  private transferToCleanup(');
  const end = source.indexOf('\n  private ',start + 1);
  const directDeletion = /\bsessions\s*\.\s*delete\s*\(/;
  assert.ok(start >= 0 && end > start,'Keep session ownership transfer in transferToCleanup()');
  assert.match(source.slice(start,end),directDeletion);
  assert.doesNotMatch(source.slice(0,start) + source.slice(end),directDeletion,
    'Move session removal through transferToCleanup() so unclosed sockets stay retryable');
});

test('stop retains an unconfirmed close and retries the same socket', async () => {
  const ev = new EventEmitter(); let sockets = 0; let ends = 0;
  const bridge = new Bridge(auth,async () => {}, () => {
    sockets++;
    return {ev,ws:transportFor(ev),user:{id:owner},async logout() {},end() {
      if (++ends === 2) ev.emit('connection.update',{connection:'close'});
    },async sendMessage() { return {}; }} as unknown as ReturnType<typeof defaultSocket>;
  },5);
  await bridge.start(account,generation,null,[]);
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'pending',request_sent:false});
  await assert.rejects(bridge.start(account,generation,null,[]));
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'stopped'});
  assert.equal(sockets,1); assert.equal(ends,2);
});

test('start failure retains a socket when closing throws, then retries it', async () => {
  const ev = new EventEmitter();
  const ws = transportFor(ev);
  const on = ev.on.bind(ev);
  let ends = 0;
  ev.on = ((name: string | symbol, listener: (...args: unknown[]) => void) => {
    if (name === 'creds.update') throw new Error('registration failed');
    return on(name,listener);
  }) as typeof ev.on;
  const bridge = new Bridge(auth,async () => {}, () => ({
    ev,ws,user:{id:owner},async logout() {},end() {
      if (++ends === 1) throw new Error('close failed');
      ev.emit('connection.update',{connection:'close'});
    },async sendMessage() { return {}; }
  }) as unknown as ReturnType<typeof defaultSocket>,5);
  await assert.rejects(bridge.start(account,generation,null,[]));
  assert.equal(ends,1);
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'stopped'});
  assert.equal(ends,2);
});

test('callback failure transfers its socket until closure is confirmed', async () => {
  const ev = new EventEmitter(); let ends = 0;
  const closing = new EventEmitter();
  const bridge = new Bridge(auth,async () => { throw new Error('callback failed'); }, () => ({
    ev,ws:transportFor(ev),user:{id:owner},async logout() {},end() {
      if (++ends === 1) {
        closing.emit('attempted');
        throw new Error('close failed');
      }
      ev.emit('connection.update',{connection:'close'});
    },async sendMessage() { return {}; }
  }) as unknown as ReturnType<typeof defaultSocket>,5);
  await bridge.start(account,generation,null,[]);
  const firstCloseAttempt = once(closing,'attempted');
  ev.emit('connection.update',{qr:'synthetic'});
  await firstCloseAttempt;
  await assert.rejects(bridge.start(account,generation,null,[]));
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'pending',request_sent:false});
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'stopped'});
  assert.equal(ends,2);
});

test('reconnect failure retains its replacement socket until close', {timeout: 3000}, async () => {
  let count = 0; let ends = 0; const first = new EventEmitter(); const second = new EventEmitter();
  const firstWs = transportFor(first);
  const secondWs = transportFor(second);
  const on = second.on.bind(second);
  const closing = new EventEmitter();
  second.on = ((name: string | symbol, listener: (...args: unknown[]) => void) => {
    if (name === 'creds.update') throw new Error('registration failed');
    return on(name,listener);
  }) as typeof second.on;
  const bridge = new Bridge(auth,async () => {}, () => {
    const isFirst = ++count === 1;
    const ev = isFirst ? first : second;
    const ws = isFirst ? firstWs : secondWs;
    return {ev,ws,user:{id:owner},async logout() {},end() {
      if (++ends === 1) {
        closing.emit('attempted');
        throw new Error('close failed');
      }
      ev.emit('connection.update',{connection:'close'});
    },async sendMessage() { return {}; }} as unknown as ReturnType<typeof defaultSocket>;
  },5);
  await bridge.start(account,generation,null,[]);
  const firstCloseAttempt = once(closing,'attempted');
  first.emit('connection.update',{connection:'close'});
  await firstCloseAttempt;
  await assert.rejects(bridge.start(account,generation,null,[]));
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'pending',request_sent:false});
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'stopped'});
  assert.equal(count,2); assert.equal(ends,2);
});

test('reconnect retains a transport still closing after Baileys reports close', {timeout: 1000}, async () => {
  const ev = new EventEmitter();
  const closing = new EventEmitter();
  let sockets = 0;
  let ends = 0;
  let transportCloses = 0;
  const ws = Object.assign(new EventEmitter(), {
    isClosed:false, isClosing:true,
    close() { transportCloses++; }
  });
  const bridge = new Bridge(auth,async () => {}, () => {
    sockets++;
    return {
      ev, ws, user:{id:owner}, async logout() {},
      async end() {
        ends++;
        ws.removeAllListeners('close');
        closing.emit('attempted');
      },
      async sendMessage() { return {}; }
    } as unknown as ReturnType<typeof defaultSocket>;
  },5);
  await bridge.start(account,generation,null,[]);
  const closeAttempt = once(closing,'attempted');
  ev.emit('connection.update',{connection:'close'});
  await closeAttempt;
  assert.equal(ws.listenerCount('close'),1);
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'pending',request_sent:false});
  await assert.rejects(bridge.start(account,generation,null,[]));
  ws.isClosed = true;
  ws.isClosing = false;
  ws.emit('close');
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'stopped'});
  assert.equal(sockets,1);
  assert.equal(ends,1);
  assert.equal(transportCloses,0);
});

test('transport close is retried when Baileys end fails and then becomes a no-op', async () => {
  const ev = new EventEmitter();
  let ends = 0;
  let transportCloses = 0;
  let sockets = 0;
  const ws = Object.assign(new EventEmitter(), {
    isClosed:false, isClosing:false,
    async close() {
      if (++transportCloses === 1) throw new Error('transport close failed');
      this.isClosed = true;
      this.emit('close');
    }
  });
  const bridge = new Bridge(auth,async () => {}, () => {
    sockets++;
    return {
      ev, ws, user:{id:owner}, async logout() {},
      async end() { if (++ends === 1) throw new Error('socket end failed'); },
      async sendMessage() { return {}; }
    } as unknown as ReturnType<typeof defaultSocket>;
  },5);
  await bridge.start(account,generation,null,[]);
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'pending',request_sent:false});
  await assert.rejects(bridge.start(account,other,null,[]));
  assert.deepEqual(await bridge.stop(account,generation,false),{state:'stopped'});
  assert.equal(transportCloses,2);
  assert.equal(ends,2);
  assert.equal(sockets,1);
});

test('logout racing a local stop never reports remote removal as confirmed', async () => {
  const ev = new EventEmitter();
  const bridge = new Bridge(auth,async () => {}, () => ({
    ev,ws:transportFor(ev),user:{id:owner},async logout() {},end() {},async sendMessage() { return {}; }
  }) as unknown as ReturnType<typeof defaultSocket>,5);
  await bridge.start(account,generation,null,[]);
  const localStop = bridge.stop(account,generation,false);
  const logout = bridge.stop(account,generation,true);
  ev.emit('connection.update',{connection:'close'});
  assert.deepEqual(await localStop,{state:'stopped'});
  assert.deepEqual(await logout,{state:'pending',request_sent:false});
});

test('local proof binds a durable revoke to a physically closed tracked socket', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-proof-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const ev = new EventEmitter();
  const ws = Object.assign(new EventEmitter(), {isClosed:false,isClosing:true,close() {}});
  const bridge = new Bridge(auth,async () => {}, () => ({
    ev,ws,user:{id:owner},async logout() { throw new Error('must not logout'); },
    end() {},async sendMessage() { return {}; }
  }) as unknown as ReturnType<typeof defaultSocket>,5,journal);
  assert.equal(await bridge.localRevocationProof(other,generation,journal.boot),undefined);
  await bridge.start(account,generation,null,[],journal.boot);
  await assert.rejects(bridge.localRevocationProof(account,generation,other));
  assert.equal(await bridge.localRevocationProof(account,generation,journal.boot),undefined);
  ws.isClosed = true; ws.isClosing = false; ws.emit('close');
  assert.deepEqual(await bridge.localRevocationProof(account,generation,journal.boot),{
    account_id:account,generation,boot_id:journal.boot,revocation:'fsynced',closure:'tracked_closed'
  });
  assert.equal(await bridge.localRevocationProof(account,other,journal.boot),undefined);
  assert.match(readFileSync(path,'utf8'), /"operation":"revoke"/);
});

test('control returns unknown for an untracked generation and rejects a stale boot', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-http-proof-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  const {bridge} = fixture(undefined,journal);
  const control = syntheticControl();
  const server = controlServer(bridge,auth,journal,false,false,control.authorize).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => { server.close(); journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const address = server.address(); assert.ok(address && typeof address !== 'string');
  const url = `http://127.0.0.1:${address.port}/internal/v1/accounts/${account}/stop`;
  const pathName = new URL(url).pathname;
  const post = (boot: string) => {
    const body = JSON.stringify({generation,logout:true,boot_id:boot,local_proof:true});
    return fetch(url,{method:'POST',headers:control.headers('POST',pathName,body,boot),body});
  };
  assert.equal((await post(other)).status,409);
  const response = await post(journal.boot);
  assert.equal(response.status,202);
  assert.deepEqual(await response.json(),{state:'pending'});
});

test('synthetic admitted HTTP start is revoked and cannot replay across owner restart', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-start-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  let journal = new CommandJournal(path);
  let live = true; let callbacks = 0; let sockets = 0;
  const ev = new EventEmitter();
  const ws = transportFor(ev);
  const bridge = new Bridge(auth,async () => {
    callbacks++;
    if (!live) throw new Error('backend admission revoked');
  },() => {
    sockets++;
    return {ev,ws,user:{id:owner},async logout() {},end() {
      ev.emit('connection.update',{connection:'close'});
    },async sendMessage() { return {}; }} as unknown as ReturnType<typeof defaultSocket>;
  },5,journal);
  const control = syntheticControl();
  let server = controlServer(bridge,auth,journal,true,false,control.authorize).listen(0,'127.0.0.1');
  await once(server,'listening');
  const address = server.address(); assert.ok(address && typeof address !== 'string');
  const root = `http://127.0.0.1:${address.port}/internal/v1/accounts/${account}`;
  const post = (op:string, body:object) => {
    const raw = JSON.stringify(body); const pathName = new URL(`${root}/${op}`).pathname;
    return fetch(`${root}/${op}`,{method:'POST',headers:control.headers('POST',pathName,raw,journal.boot),body:raw});
  };
  const oldBoot = journal.boot;
  // The backend approved a queued request before unlink committed.
  const approvedStart = {generation,allowed_chats:[],auth_state:null,boot_id:oldBoot};
  live = false;
  assert.equal((await post('start',approvedStart)).status,200);
  ev.emit('connection.update',{connection:'open'});
  await tick();
  assert.ok(callbacks > 0);
  const proof = await post('stop',{generation,logout:true,boot_id:oldBoot,local_proof:true});
  assert.equal(proof.status,200);
  assert.equal((await proof.json()).closure,'tracked_closed');
  assert.equal(ws.isClosed,true);
  assert.equal((await post('start',approvedStart)).status,409);
  assert.equal(sockets,1);
  await new Promise<void>(resolve => server.close(() => resolve()));
  journal.close();
  journal = new CommandJournal(path);
  const restarted = new Bridge(auth,async () => {},() => { throw new Error('must not open'); },5,journal);
  server = controlServer(restarted,auth,journal,true,false,control.authorize).listen(0,'127.0.0.1');
  await once(server,'listening');
  const next = server.address(); assert.ok(next && typeof next !== 'string');
  const url = `http://127.0.0.1:${next.port}/internal/v1/accounts/${account}/start`;
  const oldRaw = JSON.stringify(approvedStart); const freshRaw = JSON.stringify({...approvedStart,boot_id:journal.boot});
  const pathName = new URL(url).pathname;
  assert.equal((await fetch(url,{method:'POST',headers:control.headers('POST',pathName,oldRaw,oldBoot),body:oldRaw})).status,409);
  assert.equal((await fetch(url,{method:'POST',headers:control.headers('POST',pathName,freshRaw,journal.boot),body:freshRaw})).status,409);
  await new Promise<void>(resolve => server.close(() => resolve()));
  journal.close(); rmSync(dir,{recursive:true,force:true});
});

test('journal-owned bridge refuses reconnect without a fresh admission', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-reconnect-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path); t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const {bridge,ev} = fixture(undefined,journal);
  await bridge.start(account,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'close'});
  await new Promise(resolve => setTimeout(resolve,1100));
  assert.equal(bridge.sessions.size,0);
});

test('ambiguous factory allocation retires the actual journal-owning process', async t => {
  const {spawnSync} = await import('node:child_process');
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-factory-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  t.after(() => rmSync(dir,{recursive:true,force:true}));
  const source = `
    import { Bridge } from ${JSON.stringify(new URL('./bridge.ts',import.meta.url).href)};
    import { CommandJournal } from ${JSON.stringify(new URL('./command_journal.ts',import.meta.url).href)};
    import { writeSync } from 'node:fs';
    const journal = new CommandJournal(process.argv[1]);
    const bridge = new Bridge('synthetic',async () => {},() => {
      writeSync(1,'allocated\\n');
      throw new Error('after allocation');
    },5,journal);
    await bridge.start(${JSON.stringify(account)},${JSON.stringify(generation)},null,[],journal.boot);
    process.stdout.write('unexpected continuation\\n');
  `;
  const child = spawnSync(process.execPath,['--input-type=module','--eval',source,path],{encoding:'utf8',timeout:5000});
  assert.ifError(child.error); assert.equal(child.status,1);
  assert.match(child.stdout,/allocated/); assert.doesNotMatch(child.stdout,/unexpected continuation/);
});

test('synthetic owner death after unlink rejects stale starts on restart', {timeout: 10000}, async t => {
  const {spawn} = await import('node:child_process');
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-owner-death-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const source = `
    import { EventEmitter } from 'node:events';
    import { writeSync } from 'node:fs';
    import { createHash, createHmac } from 'node:crypto';
    import { Bridge } from ${JSON.stringify(new URL('./bridge.ts',import.meta.url).href)};
    import { CommandJournal } from ${JSON.stringify(new URL('./command_journal.ts',import.meta.url).href)};
    import { controlServer } from ${JSON.stringify(new URL('./http.ts',import.meta.url).href)};
    const journal = new CommandJournal(process.argv[1]);
    const seen = new Set();
    const authorize = async (req,path,raw,account,generation) => {
      const h = req.headers;
      const canonical = ['whatsapp-bridge-v1',req.method,path,createHash('sha256').update(raw).digest('hex'),
        h['x-bridge-expires'],h['x-bridge-boot-id'],account,generation,h['x-bridge-request-id']].join('\\n');
      const expected = createHmac('sha256',${JSON.stringify(auth)}).update(canonical).digest('hex');
      if (h['x-bridge-account-id'] !== account || h['x-bridge-generation'] !== generation ||
          h['x-bridge-boot-id'] !== journal.boot || Date.now() >= Number(h['x-bridge-expires']) * 1000 ||
          seen.has(h['x-bridge-request-id']) || h['x-bridge-signature'] !== expected) throw new Error('refused');
      seen.add(h['x-bridge-request-id']);
    };
    const bridge = new Bridge(${JSON.stringify(auth)},async () => { throw new Error('revoked backend admission'); },() => {
      const ev = new EventEmitter();
      const ws = Object.assign(new EventEmitter(),{isClosed:false,isClosing:false,close() {}});
      return {ev,ws,user:{id:'1@s.whatsapp.net'},async logout(){},end(){ws.isClosed=true;ws.emit('close');},async sendMessage(){return {};}};
    },5,journal);
    const server = controlServer(bridge,${JSON.stringify(auth)},journal,true,false,authorize).listen(0,'127.0.0.1',() => {
      writeSync(1,JSON.stringify({port:server.address().port,boot:journal.boot})+'\\n');
    });
  `;
  const children: ReturnType<typeof spawn>[] = [];
  t.after(() => { for (const child of children) if (child.exitCode === null) child.kill('SIGKILL'); rmSync(dir,{recursive:true,force:true}); });
  async function owner() {
    const child = spawn(process.execPath,['--input-type=module','--eval',source,path],{stdio:['ignore','pipe','pipe']});
    children.push(child);
    const [chunk] = await once(child.stdout!,'data');
    const info = JSON.parse(String(chunk)) as {port:number; boot:string};
    return {child,info};
  }
  const control = syntheticControl();
  const first = await owner();
  const post = (port:number,op:string,body:object) => {
    const raw = JSON.stringify(body); const pathName = `/internal/v1/accounts/${account}/${op}`;
    const boot = (body as {boot_id:string}).boot_id;
    return fetch(`http://127.0.0.1:${port}${pathName}`,{
      method:'POST',headers:control.headers('POST',pathName,raw,boot),body:raw
    });
  };
  const stale = {generation,allowed_chats:[],auth_state:null,boot_id:first.info.boot};
  // Synthetic DB approval happened before unlink; the request resumes after unlink.
  assert.equal((await post(first.info.port,'start',stale)).status,200);
  assert.equal((await post(first.info.port,'stop',{generation,logout:true,local_proof:true,boot_id:first.info.boot})).status,200);
  first.child.kill('SIGKILL'); await once(first.child,'exit');
  const next = await owner();
  assert.equal((await post(next.info.port,'start',stale)).status,409);
  assert.equal((await post(next.info.port,'start',{...stale,boot_id:next.info.boot})).status,409);
  next.child.kill('SIGKILL'); await once(next.child,'exit');
});

test('reply waits for admission and consumes the exact inbound once', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-reply-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const ev = new EventEmitter(); let sent = 0; let callbacks = 0;
  let release!: () => void; let entered!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const pending = new Promise<void>(resolve => { entered = resolve; });
  const bridge = new Bridge(auth,async route => {
    if (route === 'message') { callbacks++; entered(); await gate; }
  },state => {
    state.creds.me = {id:owner,name:'synthetic'};
    return {ev,ws:transportFor(ev),user:{id:owner},async logout() {},end() {},
      async sendMessage() { sent++; return {}; }} as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,undefined,undefined,async () => {});
  await bridge.start(account,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'open'}); await tick();
  ev.emit('messages.upsert',{type:'notify',messages:[{key:{remoteJid:owner,fromMe:true,id:'in-1'},message:{conversation:'hello'}}]});
  await pending;
  await assert.rejects(bridge.send(account,generation,owner,'x','in-1',other));
  await assert.rejects(bridge.send(account,generation,peer,'x','in-1',journal.boot,undefined,undefined,async () => {}));
  const reply = bridge.send(account,generation,owner,'reply','in-1',journal.boot,undefined,undefined,async () => {});
  await tick(); assert.equal(sent,0);
  release(); await reply; assert.equal(sent,1);
  await assert.rejects(bridge.send(account,generation,owner,'reply again','in-1',journal.boot,undefined,undefined,async () => {}));
  await assert.rejects(bridge.send(account,generation,owner,'outbound first','unknown',journal.boot,undefined,undefined,async () => {}));
  ev.emit('messages.upsert',{type:'notify',messages:[{key:{remoteJid:owner,fromMe:true,id:'in-1'},message:{conversation:'hello'}}]});
  await tick();
  assert.equal(callbacks,1);
  assert.equal(sent,1);
});

test('an uncertain send consumes its inbound reply rather than retrying', async () => {
  const ev = new EventEmitter(); let attempts = 0;
  const bridge = new Bridge(auth,async () => {},state => {
    state.creds.me = {id:owner,name:'synthetic'};
    return {ev,ws:transportFor(ev),user:{id:owner},async logout() {},end() {},
      async sendMessage() { attempts++; throw new Error('unknown acceptance'); }} as unknown as ReturnType<typeof defaultSocket>;
  },5);
  await bridge.start(account,generation,null,[]);
  ev.emit('connection.update',{connection:'open'}); await tick();
  ev.emit('messages.upsert',{type:'notify',messages:[{key:{remoteJid:owner,fromMe:true,id:'uncertain'},message:{conversation:'hello'}}]});
  await tick();
  await assert.rejects(bridge.send(account,generation,owner,'reply','uncertain'));
  await assert.rejects(bridge.send(account,generation,owner,'reply','uncertain'));
  assert.equal(attempts,1);
});

test('HTTP replies require current boot and the admitted inbound chat', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-send-http-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  const {bridge,ev,inbound} = fixture(undefined,journal,auth,async () => {});
  const control = syntheticControl();
  const server = controlServer(bridge,auth,journal,false,false,control.authorize,async () => {}).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => { server.close(); journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const address = server.address(); assert.ok(address && typeof address !== 'string');
  const root = `http://127.0.0.1:${address.port}/internal/v1/accounts/${account}`;
  const post = (op:string, body:object) => {
    const raw = JSON.stringify(body); const pathName = new URL(`${root}/${op}`).pathname;
    return fetch(`${root}/${op}`,{method:'POST',headers:control.headers('POST',pathName,raw,journal.boot),body:raw});
  };
  await bridge.start(account,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'open'}); await tick();
  inbound(owner,true,'inbound-1'); await tick();
  const payload = {generation,boot_id:journal.boot,chat_id:owner,reply_to_message_id:'inbound-1',text:'reply'};
  assert.equal((await post('send',{...payload,boot_id:other})).status,409);
  assert.equal((await post('send',{...payload,chat_id:'1@g.us'})).status,400);
  assert.equal((await post('send',{...payload,reply_to_message_id:'not-admitted'})).status,403);
  assert.equal((await post('send',payload)).status,200);
  assert.equal((await post('send',payload)).status,403);
  assert.equal((await post('stop',{generation,logout:true,local_proof:true,boot_id:journal.boot})).status,200);
  assert.equal((await post('send',payload)).status,409);
});

test('a stalled write cannot block revoke or permit closure acknowledgement', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-stalled-send-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const ev = new EventEmitter(); const ws = transportFor(ev);
  let finish!: () => void;
  const pending = new Promise<void>(resolve => { finish = resolve; });
  const bridge = new Bridge(auth,async () => {},state => {
    state.creds.me = {id:owner,name:'synthetic'};
    return {ev,ws,user:{id:owner},async logout() { throw new Error('offline'); },
      end() { ev.emit('connection.update',{connection:'close'}); },
      sendMessage() { return pending; }} as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,undefined,undefined,async () => {});
  await bridge.start(account,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'open'}); await tick();
  ev.emit('messages.upsert',{type:'notify',messages:[{key:{remoteJid:owner,fromMe:true,id:'in-1'},message:{conversation:'hello'}}]});
  await tick();
  const send = bridge.send(account,generation,owner,'reply','in-1',journal.boot,undefined,undefined,async () => {});
  await tick();
  assert.equal(await bridge.localRevocationProof(account,generation,journal.boot),undefined);
  assert.equal(ws.isClosed,true);
  assert.match(readFileSync(path,'utf8'), /"operation":"revoke"/);
  await assert.rejects(bridge.start(account,generation,null,[],journal.boot));
  finish(); await send;
  assert.equal((await bridge.localRevocationProof(account,generation,journal.boot))?.closure,'tracked_closed');
});

test('persisted reservation blocks redelivery after eviction and owner restart', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-reservation-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  let journal = new CommandJournal(path);
  const first = fixture(undefined,journal,auth,async () => {});
  await first.bridge.start(account,generation,null,[],journal.boot);
  first.ev.emit('connection.update',{connection:'open'}); await tick();
  first.inbound(owner,true,'same-id'); await tick();
  await first.bridge.send(account,generation,owner,'first','same-id',journal.boot,undefined,undefined,async () => {});
  for (let i=0;i<1001;i++) first.inbound(owner,true,`other-${i}`);
  await tick(); await tick();
  first.inbound(owner,true,'same-id'); await tick(); await tick();
  await assert.rejects(first.bridge.send(account,generation,owner,'duplicate','same-id',journal.boot,undefined,undefined,async () => {}));
  journal.close(); journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const restarted = fixture(undefined,journal,'synthetic-rotated-secret',async () => {});
  await restarted.bridge.start(account,generation,null,[],journal.boot);
  restarted.ev.emit('connection.update',{connection:'open'}); await tick();
  restarted.inbound(owner,true,'same-id'); await tick();
  await assert.rejects(restarted.bridge.send(account,generation,owner,'duplicate','same-id',journal.boot,undefined,undefined,async () => {}));
  const records = readFileSync(path,'utf8');
  assert.doesNotMatch(records,/s\.whatsapp\.net|same-id/);
});

test('pacing refusal leaves the same inbound unreserved for a later send', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-pacing-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const {bridge,ev,inbound} = fixture(undefined,journal,auth,async () => {});
  await bridge.start(account,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'open'}); await tick();
  inbound(owner,true,'first'); inbound(owner,true,'paced'); await tick(); await tick();
  await bridge.send(account,generation,owner,'first','first',journal.boot,undefined,undefined,async () => {});
  await assert.rejects(bridge.send(account,generation,owner,'later','paced',journal.boot,undefined,undefined,async () => {}),
    (error: unknown) => error instanceof Error && 'status' in error && error.status === 429);
  assert.equal(readFileSync(path,'utf8').trim().split('\n').length,1);
  await new Promise(resolve => setTimeout(resolve,1550));
  await bridge.send(account,generation,owner,'later','paced',journal.boot,undefined,undefined,async () => {});
  assert.equal(readFileSync(path,'utf8').trim().split('\n').length,2);
});

test('a synchronous vendor throw keeps closure proof pending', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-send-throw-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const ev = new EventEmitter(); const ws = transportFor(ev);
  const bridge = new Bridge(auth,async () => {},state => {
    state.creds.me = {id:owner,name:'synthetic'};
    return {ev,ws,user:{id:owner},async logout() {},end() { ev.emit('connection.update',{connection:'close'}); },
      sendMessage() { throw new Error('unknown write'); }} as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,undefined,undefined,async () => {});
  await bridge.start(account,generation,null,[],journal.boot);
  ev.emit('connection.update',{connection:'open'}); await tick();
  ev.emit('messages.upsert',{type:'notify',messages:[{key:{remoteJid:owner,fromMe:true,id:'in-throw'},message:{conversation:'hello'}}]});
  await tick();
  await assert.rejects(bridge.send(account,generation,owner,'reply','in-throw',journal.boot,undefined,undefined,async () => {}));
  assert.equal(await bridge.localRevocationProof(account,generation,journal.boot),undefined);
  assert.equal(ws.isClosed,true);
  assert.match(readFileSync(path,'utf8'), /"operation":"revoke"/);
});

test('synthetic recovery serializes fresh admission, revoke and boot fencing', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-recovery-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const saved = JSON.parse(JSON.stringify({creds:initAuthCreds(),keys:{}},BufferJSON.replacer));
  let entered!: () => void; let resume!: () => void;
  const approved = new Promise<void>(resolve => { entered=resolve; });
  const pause = new Promise<void>(resolve => { resume=resolve; });
  let opens=0; let callbacks=0; let block=true;
  const bridge = new Bridge(auth,async () => {},state => {
    opens++; state.creds.me = {id:owner,name:'synthetic'};
    const ev = new EventEmitter(); const ws = transportFor(ev);
    return {ev,ws,user:{id:owner},async logout() {},end() { ev.emit('connection.update',{connection:'close'}); },
      async sendMessage() { return {}; }} as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,async (id,gen,boot,admissionId) => {
    callbacks++; if (block) { entered(); await pause; }
    return {account_id:id,generation:gen,boot_id:boot,admission_id:admissionId,organization_id:other,owner_user_id:other,
      auth_state:saved,allowed_chats:[]};
  });
  await assert.rejects(bridge.recover(account,generation,other));
  assert.equal(callbacks,0);
  const opening = bridge.recover(account,generation,journal.boot);
  await approved;
  const revoking = bridge.localRevocationProof(account,generation,journal.boot);
  await tick(); assert.equal(opens,0);
  resume(); await opening;
  const proof = await revoking;
  assert.equal(opens,1); assert.equal(proof?.closure,'tracked_closed');
  await assert.rejects(bridge.recover(account,generation,journal.boot));
  assert.equal(callbacks,1);
  block=false;
  await bridge.recover(other,other,journal.boot);
  assert.equal(opens,2);
});

test('synthetic reconnect obtains fresh admission before reopening', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-reconnect-admission-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const saved = JSON.parse(JSON.stringify({creds:initAuthCreds(),keys:{}},BufferJSON.replacer));
  let opens=0; let checks=0; let first!: EventEmitter;
  const bridge = new Bridge(auth,async () => {},state => {
    opens++; state.creds.me = {id:owner,name:'synthetic'};
    const ev = new EventEmitter(); if (opens === 1) first=ev;
    const ws = transportFor(ev);
    return {ev,ws,user:{id:owner},async logout() {},end() { ev.emit('connection.update',{connection:'close'}); },
      async sendMessage() { return {}; }} as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,async (id,gen,boot,admissionId) => {
    checks++;
    return {account_id:id,generation:gen,boot_id:boot,admission_id:admissionId,organization_id:other,owner_user_id:other,
      auth_state:saved,allowed_chats:[]};
  },undefined,async () => {});
  await bridge.start(account,generation,null,[],journal.boot);
  first.emit('connection.update',{connection:'open'}); await tick();
  first.emit('connection.update',{connection:'close'});
  for (let i=0;i<100 && opens<2;i++) await new Promise(resolve => setTimeout(resolve,10));
  assert.equal(checks,1); assert.equal(opens,2);
});

test('synthetic reconciliation treats snapshots as candidates and rechecks admission', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-reconcile-admission-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  const tls = syntheticTls(dir);
  const config: Record<string,string> = {
    WHATSAPP_BACKEND_PRIVATE_IP:'127.0.0.1', WHATSAPP_BACKEND_CA_FILE:tls.file('ca.crt'),
    WHATSAPP_BACKEND_CLIENT_CERT_FILE:tls.file('client.crt'), WHATSAPP_BACKEND_CLIENT_KEY_FILE:tls.file('client.key')
  };
  const previous = Object.fromEntries(Object.keys(config).map(key => [key,process.env[key]]));
  Object.assign(process.env,config);
  const saved = JSON.parse(JSON.stringify({creds:initAuthCreds(),keys:{}},BufferJSON.replacer));
  let requests=0; let opens=0; let includeFresh=false;
  const backend = createTlsServer({key:readFileSync(tls.file('server.key')),cert:readFileSync(tls.file('server.crt')),
    ca:readFileSync(tls.file('ca.crt')),requestCert:true,rejectUnauthorized:true},(req,res) => {
    if (req.url?.endsWith('/recovery-candidates')) {
      res.writeHead(200,{'content-type':'application/json'});
      const accounts = [{account_id:account,generation,auth_state:{stale:true},allowed_chats:[]}];
      if (includeFresh) accounts.push({account_id:other,generation:other,auth_state:{stale:true},allowed_chats:[]});
      res.end(JSON.stringify({accounts}));
      return;
    }
    if (req.url?.endsWith('/recovery-admission')) {
      requests++; const chunks: Buffer[]=[];
      req.on('data',chunk => chunks.push(chunk)); req.on('end',() => {
        const body = JSON.parse(Buffer.concat(chunks).toString());
        res.writeHead(200,{'content-type':'application/json'});
        res.end(JSON.stringify({...body,organization_id:other,owner_user_id:other,auth_state:saved,allowed_chats:[]}));
      });
      return;
    }
    res.writeHead(204); res.end();
  }).listen(0,'127.0.0.1');
  await once(backend,'listening');
  t.after(() => {
    backend.close(); journal.close();
    for (const [key,value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[key]; else process.env[key] = value;
    }
    rmSync(dir,{recursive:true,force:true});
  });
  const address=backend.address(); assert.ok(address && typeof address !== 'string');
  const client=backendClient(`https://127.0.0.1:${address.port}`,auth,journal.boot);
  const bridge=new Bridge(auth,client.callback,state => {
    opens++; state.creds.me={id:owner,name:'synthetic'};
    const ev=new EventEmitter(); const ws=transportFor(ev);
    return {ev,ws,user:{id:owner},async logout() {},end() {ev.emit('connection.update',{connection:'close'});},
      async sendMessage() {return {};}} as unknown as ReturnType<typeof defaultSocket>;
  },5,journal,client.recovery);
  assert.deepEqual(await client.reconcile(bridge,journal.boot,true),{recovered:1,refused:0});
  assert.equal(requests,1); assert.equal(opens,1);
  assert.equal((await bridge.localRevocationProof(account,generation,journal.boot))?.closure,'tracked_closed');
  includeFresh=true;
  assert.deepEqual(await client.reconcile(bridge,journal.boot,true),{recovered:1,refused:1});
  assert.equal(requests,2); assert.equal(opens,2);
});

test('generation recheck signs the inner envelope with the control secret', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-recheck-secrets-'));
  const tls = syntheticTls(dir);
  const config: Record<string,string> = {
    WHATSAPP_BACKEND_PRIVATE_IP:'127.0.0.1', WHATSAPP_BACKEND_CA_FILE:tls.file('ca.crt'),
    WHATSAPP_BACKEND_CLIENT_CERT_FILE:tls.file('client.crt'), WHATSAPP_BACKEND_CLIENT_KEY_FILE:tls.file('client.key')
  };
  const previous = Object.fromEntries(Object.keys(config).map(key => [key,process.env[key]]));
  Object.assign(process.env,config);
  const callbackSecret = 'synthetic-callback-secret-0123456789';
  const controlSecret = 'synthetic-control-secret-0123456789';
  const boot = randomUUID();
  let captured: {headers: IncomingMessage['headers']; body: Record<string,unknown>} | undefined;
  const backend = createTlsServer({key:readFileSync(tls.file('server.key')),cert:readFileSync(tls.file('server.crt')),
    ca:readFileSync(tls.file('ca.crt')),requestCert:true,rejectUnauthorized:true},(req,res) => {
    const chunks: Buffer[]=[]; req.on('data',chunk => chunks.push(chunk)); req.on('end',() => {
      captured = {headers:req.headers, body:JSON.parse(Buffer.concat(chunks).toString())};
      res.writeHead(204); res.end();
    });
  }).listen(0,'127.0.0.1');
  await once(backend,'listening');
  t.after(() => {
    backend.close();
    for (const [key,value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[key]; else process.env[key] = value;
    }
    rmSync(dir,{recursive:true,force:true});
  });
  const address=backend.address(); assert.ok(address && typeof address !== 'string');
  const client=backendClient(`https://127.0.0.1:${address.port}`,callbackSecret,boot,controlSecret);
  await client.recheckGeneration(account,generation);
  assert.ok(captured);
  const {headers,body} = captured;
  const sign = (secret:string, method:string, path:string, digest:string, expires:string, envelopeBoot:string, id:string) =>
    createHmac('sha256',secret).update(['whatsapp-bridge-v1',method,path,digest,expires,envelopeBoot,account,generation,id].join('\n')).digest('hex');
  // The outer authorize-control call is a callback; the inner envelope it
  // carries is a control request and must not verify under the callback secret.
  assert.equal(headers['x-bridge-signature'], sign(callbackSecret,'POST',
    '/api/v1/channels/whatsapp-personal/bridge/authorize-control',
    createHash('sha256').update(JSON.stringify(body)).digest('hex'),
    String(headers['x-bridge-expires']),boot,String(headers['x-bridge-request-id'])));
  assert.equal(body.signature, sign(controlSecret,'POST',String(body.path),String(body.body_digest),
    String(body.expires),boot,String(body.request_id)));
  assert.notEqual(body.signature, sign(callbackSecret,'POST',String(body.path),String(body.body_digest),
    String(body.expires),boot,String(body.request_id)));
  // Without the control secret the envelope cannot be synthesized at all.
  await assert.rejects(backendClient(`https://127.0.0.1:${address.port}`,callbackSecret,boot)
    .recheckGeneration(account,generation), Refused);
});

test('synthetic recovery refuses mismatched or malformed admission bindings', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-recovery-binding-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  const saved = JSON.parse(JSON.stringify({creds:initAuthCreds(),keys:{}},BufferJSON.replacer));
  let opens=0; let field='';
  const bridge = new Bridge(auth,async () => {},() => { opens++; throw new Error('must not open'); },5,journal,
    async (id,gen,boot,admissionId) => {
      const row: Record<string,unknown> = {account_id:id,generation:gen,boot_id:boot,admission_id:admissionId,
        organization_id:other,owner_user_id:other,auth_state:saved,allowed_chats:[]};
      row[field] = field === 'organization_id' || field === 'owner_user_id' ? 'invalid' : other;
      return row;
    });
  for (field of ['account_id','generation','boot_id','admission_id','organization_id','owner_user_id']) {
    await assert.rejects(bridge.recover(account,generation,journal.boot));
  }
  assert.equal(opens,0);
});

test('a stalled recovery admission times out and cannot prevent durable revoke', async t => {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-recovery-timeout-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  const journal = new CommandJournal(path);
  t.after(() => { journal.close(); rmSync(dir,{recursive:true,force:true}); });
  let entered!: () => void; let resume!: () => void; let opens=0;
  const waiting = new Promise<void>(resolve => { entered=resolve; });
  const pending = new Promise<void>(resolve => { resume=resolve; });
  const saved = JSON.parse(JSON.stringify({creds:initAuthCreds(),keys:{}},BufferJSON.replacer));
  const bridge = new Bridge(auth,async () => {},() => { opens++; throw new Error('must not open'); },5,journal,
    async (id,gen,boot,admissionId) => { entered(); await pending; return {
      account_id:id,generation:gen,boot_id:boot,admission_id:admissionId,
      organization_id:other,owner_user_id:other,auth_state:saved,allowed_chats:[]
    }; },5);
  const attempt = bridge.recover(account,generation,journal.boot);
  await waiting;
  const stop = bridge.localRevocationProof(account,generation,journal.boot);
  await assert.rejects(attempt);
  assert.equal(await stop,undefined);
  assert.match(readFileSync(path,'utf8'), /"operation":"revoke"/);
  resume(); await tick();
  assert.equal(opens,0);
  await assert.rejects(bridge.recover(account,generation,journal.boot));
});
