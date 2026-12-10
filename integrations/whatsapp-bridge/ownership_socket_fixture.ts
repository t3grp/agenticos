// SPDX-License-Identifier: GPL-3.0-only
// Synthetic-only socket factory for the process ownership test. No network.
import { EventEmitter } from 'node:events';
import { verifyOwnership } from './ownership.ts';
import { Bridge } from './bridge.ts';

verifyOwnership();
const bridge = new Bridge('synthetic-secret', async () => {}, () => {
  process.stdout.write('synthetic-socket-created\n');
  return {ev:new EventEmitter(), user:{id:'1@s.whatsapp.net'}, end(){}, async logout(){}, async sendMessage(){return {};}} as never;
});
await bridge.start('00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000002',null,[]);
setInterval(() => {}, 1000);
