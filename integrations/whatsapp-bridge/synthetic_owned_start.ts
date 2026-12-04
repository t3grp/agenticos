// SPDX-License-Identifier: GPL-3.0-only
// Synthetic process fixture: no WhatsApp network is used.
import { EventEmitter } from 'node:events';
import { openSync, constants, closeSync } from 'node:fs';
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
const backend = backendClient(process.env.BACKEND_URL!,secret);
const bridge = new Bridge(secret,backend.callback,state => {
  state.creds.me = {id:'1@s.whatsapp.net',name:'synthetic'};
  const ev = new EventEmitter();
  const ws = Object.assign(new EventEmitter(),{isClosed:false,isClosing:false,close() {}});
  queueMicrotask(() => ev.emit('connection.update',{connection:'open'}));
  return {ev,ws,user:{id:'1@s.whatsapp.net'},async logout() {},end() {
    ws.isClosed = true; ws.emit('close');
  },async sendMessage() { return {}; }} as unknown as ReturnType<typeof defaultSocket>;
},10,journal);
controlServer(bridge,secret,journal,true).listen(Number(process.env.WHATSAPP_BRIDGE_PORT),'127.0.0.1');
