// SPDX-License-Identifier: GPL-3.0-only
import { Bridge } from './bridge.ts';
import { spawnSync } from 'node:child_process';
import { backendClient, controlServer } from './http.ts';

function verifyOwnership() {
  const fd = Number(process.env.WHATSAPP_BRIDGE_OWNERSHIP_FD);
  if (!Number.isSafeInteger(fd) || fd < 3) throw new Error('ownership_unavailable');
  const check = spawnSync('python3',['process_ownership.py','verify','3'],{
    stdio:['ignore','ignore','ignore',fd], env:process.env
  });
  if (check.error || check.status !== 0) throw new Error('ownership_unavailable');
}

async function main() {
  verifyOwnership();
  const secret = process.env.WHATSAPP_BRIDGE_SHARED_SECRET;
  const origin = process.env.BACKEND_URL;
  const port = Number(process.env.WHATSAPP_BRIDGE_PORT ?? 8098);
  if (!secret || Buffer.byteLength(secret) < 32 || !origin ||
      !Number.isInteger(port) || port < 1 || port > 65535) throw new Error('invalid_configuration');
  const backend = backendClient(origin,secret);
  const bridge = new Bridge(secret,backend.callback);
  await backend.reconcile(bridge);
  const server = controlServer(bridge,secret);
  server.listen(port,process.env.WHATSAPP_BRIDGE_BIND ?? '127.0.0.1');
  function stop() {
    server.close();
    void Promise.allSettled(Array.from(bridge.sessions.values(),
      session => bridge.stop(session.account,session.generation,false))).then(() => process.exit(0));
  }
  process.once('SIGTERM',stop);
  process.once('SIGINT',stop);
}
main().catch(() => {
  process.stderr.write('WhatsApp bridge initialization failed. Check service configuration and backend availability.\n');
  process.exit(1);
});
