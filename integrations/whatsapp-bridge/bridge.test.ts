// SPDX-License-Identifier: GPL-3.0-only
import assert from 'node:assert/strict';
import { EventEmitter, once } from 'node:events';
import test from 'node:test';
import { setImmediate as tick } from 'node:timers/promises';
import { Bridge } from './bridge.ts';
import type { defaultSocket } from './bridge.ts';
import { controlServer } from './http.ts';

const account = '00000000-0000-4000-8000-000000000001';
const generation = '00000000-0000-4000-8000-000000000002';
const other = '00000000-0000-4000-8000-000000000003';
const owner = '1@s.whatsapp.net';
const peer = '2@s.whatsapp.net';
const auth = 'synthetic-only-bridge-test-credential';
function fixture() {
  const ev = new EventEmitter();
  const calls: {route:string; body: Record<string,unknown>}[] = [];
  let loggedOut = false;
  const socket = {
    ev, user: {id: owner}, async logout() { loggedOut = true; }, end() {},
    async sendMessage() { return {}; }
  };
  const bridge = new Bridge(auth, async (route,body) => { calls.push({route,body}); },
    () => socket as unknown as ReturnType<typeof defaultSocket>);
  function inbound(chat: string, fromMe: boolean, id: string, type = 'notify') {
    ev.emit('messages.upsert',{type,messages:[{key:{remoteJid:chat,fromMe,id},message:{conversation:'hello'}}]});
  }
  return {bridge,ev,calls,inbound,loggedOut:() => loggedOut};
}
test('socket admits live text from self and selected peers and fences logout and echoes', async () => {
  const {bridge,ev,calls,inbound,loggedOut} = fixture();
  await bridge.start(account,generation,null,[peer]);
  ev.emit('connection.update',{connection:'open'});
  await tick();
  await assert.rejects(bridge.send(account,generation,peer,'unsolicited'));
  inbound('3@s.whatsapp.net',false,'other');
  inbound('1@g.us',false,'group');
  inbound(owner,true,'history','append');
  inbound(peer,true,'outgoing');
  inbound(owner,true,'self');
  inbound(peer,false,'peer');
  await tick();
  assert.deepEqual(calls.filter(c=>c.route==='message').map(c=>c.body.message_id),['self','peer']);
  const id = await bridge.send(account,generation,owner,'reply');
  inbound(owner,true,id);
  await tick();
  assert.equal(calls.filter(c=>c.route==='message').length,2);
  await assert.rejects(bridge.send(account,generation,owner,'too fast'));
  await assert.rejects(bridge.stop(account,other,true));
  await bridge.stop(account,generation,true);
  assert.ok(loggedOut());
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
  const {bridge} = fixture();
  await bridge.start(account,generation,null,[]);
  const server = controlServer(bridge,auth).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => server.close());
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const url = 'http://127.0.0.1:'+address.port+'/internal/v1/accounts/'+account+'/contacts?generation=';
  assert.equal((await fetch(url+generation)).status,401);
  const headers = {authorization:'Bearer '+auth};
  assert.equal((await fetch(url+other,{headers})).status,409);
  assert.deepEqual(await (await fetch(url+generation,{headers})).json(),{contacts:[]});
});
test('HTTP rejects non-canonical device JIDs before opening a socket', async t => {
  const {bridge} = fixture();
  const server = controlServer(bridge,auth).listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => server.close());
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const response = await fetch('http://127.0.0.1:'+address.port+
    '/internal/v1/accounts/'+account+'/start',{
      method:'POST',
      headers:{authorization:'Bearer '+auth,'content-type':'application/json'},
      body:JSON.stringify({generation,auth_state:null,allowed_chats:['2:7@s.whatsapp.net']})
    });
  assert.equal(response.status,400);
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
  await assert.rejects(bridge.send(account,generation,peer,'reply'));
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
