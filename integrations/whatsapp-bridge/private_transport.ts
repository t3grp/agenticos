// SPDX-License-Identifier: GPL-3.0-only
// Dedicated mTLS transport: no proxy environment, redirect, or insecure fallback.
import { readFileSync } from 'node:fs';
import { Agent, request } from 'node:https';
import { isIP } from 'node:net';
import { Readable } from 'node:stream';

function privateV4(host: string): boolean {
  if (isIP(host) !== 4) return false;
  const [a,b] = host.split('.').map(Number);
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168) || (a === 169 && b === 254);
}

export function privateTransport(origin: URL) {
  const expected = process.env.WHATSAPP_BACKEND_PRIVATE_IP;
  const caPath = process.env.WHATSAPP_BACKEND_CA_FILE;
  const certPath = process.env.WHATSAPP_BACKEND_CLIENT_CERT_FILE;
  const keyPath = process.env.WHATSAPP_BACKEND_CLIENT_KEY_FILE;
  if (origin.protocol !== 'https:' || !expected || origin.hostname !== expected || !privateV4(expected) ||
      !caPath || !certPath || !keyPath) throw new Error('private_transport_unavailable');
  let agent: Agent;
  try {
    agent = new Agent({ca:readFileSync(caPath),cert:readFileSync(certPath),key:readFileSync(keyPath),
      rejectUnauthorized:true});
  } catch { throw new Error('private_transport_unavailable'); }
  return async (url: URL, options: {method?:string; headers:Record<string,string>; body?:string; signal:AbortSignal}) => {
    if (url.origin !== origin.origin) throw new Error('private_transport_unavailable');
    return await new Promise<Response>((resolve,reject) => {
      const outgoing = request(url,{method:options.method ?? 'GET',headers:options.headers,
        signal:options.signal,agent},incoming => {
        const status = incoming.statusCode ?? 502;
        if (status < 200 || status > 599) {
          incoming.destroy(); reject(new Error('private_transport_unavailable')); return;
        }
        const noBody = [204,205,304].includes(status);
        if (noBody) incoming.resume();
        const body = noBody ? null : Readable.toWeb(incoming) as ReadableStream<Uint8Array>;
        resolve(new Response(body,{status}));
      });
      outgoing.on('error',() => reject(new Error('private_transport_unavailable')));
      outgoing.end(options.body);
    });
  };
}
