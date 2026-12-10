// SPDX-License-Identifier: GPL-3.0-only
import { Bridge } from './bridge.ts';
import { verifyOwnership, verifyJournal } from './ownership.ts';
import { openSync, constants, closeSync, readFileSync } from 'node:fs';
import { CommandJournal } from './command_journal.ts';
import { backendClient, controlServer } from './http.ts';

async function main() {
  // Both independent checks are required; missing or misspelled values stay off.
  if (process.env.ENVIRONMENT !== 'staging' ||
      process.env.WHATSAPP_PERSONAL_STAGING_ACTIVATION !== 'true')
    throw new Error('invalid_configuration');
  verifyOwnership();
  const secretFile = process.env.WHATSAPP_BRIDGE_SHARED_SECRET_FILE;
  const secret = secretFile !== undefined
    ? readFileSync(secretFile, 'utf8')
    : process.env.WHATSAPP_BRIDGE_SHARED_SECRET;
  const origin = process.env.BACKEND_URL;
  const port = Number(process.env.WHATSAPP_BRIDGE_PORT ?? 8098);
  if (!secret || Buffer.byteLength(secret) < 32 || !origin ||
      !Number.isInteger(port) || port < 1 || port > 65535) throw new Error('invalid_configuration');
  if (new URL(origin).protocol !== 'https:') throw new Error('invalid_configuration');
  const path = process.env.WHATSAPP_BRIDGE_JOURNAL_PATH;
  if (!path) throw new Error('ownership_unavailable');
  const fd = openSync(path, constants.O_RDWR | constants.O_APPEND | constants.O_NOFOLLOW);
  try { verifyJournal(fd); }
  catch (error) { closeSync(fd); throw error; }
  const journal = new CommandJournal(fd);
  const backend = backendClient(origin,secret,journal.boot);
  await backend.registerOwner();
  const bridge = new Bridge(secret,backend.callback,undefined,undefined,journal,backend.recovery,undefined,backend.recheckGeneration);
  const server = controlServer(bridge,secret,journal,true,true,backend.authorizeControl,backend.recheckGeneration);
  // A private proxy must terminate TLS on the same host; never expose control directly.
  const bind = process.env.WHATSAPP_BRIDGE_BIND ?? '127.0.0.1';
  if (bind !== '127.0.0.1' && bind !== '::1') throw new Error('invalid_configuration');
  server.listen(port,bind,() => {
    void backend.reconcile(bridge,journal.boot,true).catch(() => {
      process.stderr.write('WhatsApp bridge recovery failed.\n');
    });
  });
  function stop() {
    server.close();
    void Promise.allSettled(Array.from(bridge.sessions.values(),
      session => bridge.stop(session.account,session.generation,false))).then(() => process.exit(0));
  }
  process.once('SIGTERM',stop);
  process.once('SIGINT',stop);
}
main().catch((error: unknown) => {
  const reason = error instanceof Error && error.message === 'ownership_unavailable'
    ? 'WhatsApp bridge ownership unavailable.\n'
    : 'WhatsApp bridge initialization failed. Check service configuration and backend availability.\n';
  process.stderr.write(reason);
  process.exit(1);
});
