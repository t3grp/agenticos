// SPDX-License-Identifier: GPL-3.0-only
// Synthetic process fixture: no WhatsApp network is used.
import { EventEmitter } from 'node:events';
import { openSync, constants, closeSync, writeSync } from 'node:fs';
import { Bridge } from './bridge.ts';
import type { defaultSocket } from './bridge.ts';
import { CommandJournal } from './command_journal.ts';
import { backendClient, controlServer } from './http.ts';
import { verifyJournal, verifyOwnership } from './ownership.ts';

verifyOwnership();
const fd = openSync(process.env.WHATSAPP_BRIDGE_JOURNAL_PATH!, constants.O_RDWR | constants.O_APPEND | constants.O_NOFOLLOW);
try { verifyJournal(fd); } catch (error) { closeSync(fd); throw error; }
const journal = new CommandJournal(fd);
const secret = process.env.WHATSAPP_BRIDGE_SHARED_SECRET!;
// The shared secret is the callback direction; control requests are signed
// with the distinct control secret when the harness provides one.
const controlSecret = process.env.WHATSAPP_BRIDGE_CONTROL_SECRET ?? secret;
const backend = backendClient(process.env.BACKEND_URL!,secret,journal.boot,controlSecret);
await backend.registerOwner();
const bridge = new Bridge(secret,async (route,body) => {
  await backend.callback(route,body);
  if (route === 'message' && process.env.WHATSAPP_TEST_REPLY === '1') writeSync(1,'callback-message\n');
},state => {
  if (process.env.WHATSAPP_TEST_PAUSE_FACTORY === '1') {
    writeSync(1,'factory-paused\n');
    process.kill(process.pid,'SIGSTOP');
  }
  writeSync(1,'socket-created\n');
  state.creds.me = {id:'1@s.whatsapp.net',name:'synthetic'};
  const ev = new EventEmitter();
  const ws = Object.assign(new EventEmitter(),{isClosed:false,isClosing:false,close() {}});
  if (process.env.WHATSAPP_TEST_AUTO_RECONNECT === '1') {
    process.env.WHATSAPP_TEST_AUTO_RECONNECT = '0';
    process.once('SIGUSR1',() => {
      ws.isClosed = true; ws.emit('close');
      ev.emit('connection.update',{connection:'close'});
    });
  }
  queueMicrotask(() => {
    ev.emit('connection.update',{connection:'open'});
    if (process.env.WHATSAPP_TEST_REPLY === '1') setTimeout(() => {
      ev.emit('messages.upsert',{type:'notify',messages:[{
        key:{remoteJid:'1@s.whatsapp.net',fromMe:true,id:'synthetic-inbound'},
        message:{conversation:'synthetic hello'}
      }, {
        key:{remoteJid:'1@s.whatsapp.net',fromMe:true,id:'synthetic-late'},
        message:{conversation:'synthetic second hello'}
      }]});
    },100);
  });
  return {ev,ws,user:{id:'1@s.whatsapp.net'},async logout() {},end() {
    ws.isClosed = true; writeSync(1,'socket-closed\n'); ws.emit('close');
  },async sendMessage() { writeSync(1,'socket-write\n'); return {}; }} as unknown as ReturnType<typeof defaultSocket>;
},10,journal,process.env.WHATSAPP_TEST_RECOVERY === '1' ? backend.recovery : undefined,undefined,backend.recheckGeneration);
controlServer(bridge,controlSecret,journal,true,process.env.WHATSAPP_TEST_RECOVERY === '1',backend.authorizeControl,backend.recheckGeneration).listen(Number(process.env.WHATSAPP_BRIDGE_PORT),'127.0.0.1',() => {
  writeSync(1,`ready:${process.pid}\n`);
});
