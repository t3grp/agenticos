// SPDX-License-Identifier: GPL-3.0-only
// Some Signal dependencies call global console directly with session objects.
// Install before importing the socket library, including during module setup.
import { Console } from 'node:console';
import { Writable } from 'node:stream';

const discard = new Writable({ write(_chunk,_encoding,done) { done(); } });
globalThis.console = new Console(discard,discard);
function fatal() {
  process.stderr.write('WhatsApp bridge stopped unexpectedly.\n');
  process.exit(1);
}
process.on('uncaughtException',fatal);
process.on('unhandledRejection',fatal);
