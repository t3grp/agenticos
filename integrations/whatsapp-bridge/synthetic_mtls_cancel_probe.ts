// SPDX-License-Identifier: GPL-3.0-only
// Synthetic-only control: no ownership file, WhatsApp network or real credentials.
import { once } from 'node:events';
import { writeSync } from 'node:fs';
import { backendClient } from './http.ts';

const mode = process.argv[2];
if (!['cancel', 'kill', 'read', 'reset'].includes(mode)) throw new Error('invalid synthetic mode');
const origin = process.env.WHATSAPP_TEST_ORIGIN;
if (!origin || new URL(origin).hostname !== '127.0.0.1') throw new Error('synthetic loopback required');
const id = '00000000-0000-4000-8000-000000000001';
const boot = '00000000-0000-4000-8000-000000000002';
const backend = backendClient(origin, 'synthetic-only-secret-0123456789abcdef', boot);
const originalCancel = ReadableStream.prototype.cancel;
ReadableStream.prototype.cancel = async function(reason?: unknown) {
  writeSync(1, 'cancel-entered\n');
  process.stdin.resume();
  await once(process.stdin, 'data');
  writeSync(1, 'cancel-invoked\n');
  const result = await originalCancel.call(this, reason);
  writeSync(1, 'cancel-completed\n');
  return result;
};
try {
  if (mode === 'read') {
    const result = await backend.recovery(id,id,boot,id);
    if (JSON.stringify(result) !== '{"synthetic":true}') throw new Error('unexpected synthetic result');
    writeSync(1, 'read-completed\n');
  } else {
    await backend.callback('status', {account_id:id,generation:id});
    writeSync(1, 'callback-completed\n');
  }
} catch {
  writeSync(1, 'call-failed\n');
  process.exitCode = 1;
}
