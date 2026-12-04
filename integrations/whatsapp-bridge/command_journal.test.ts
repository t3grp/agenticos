// SPDX-License-Identifier: GPL-3.0-only
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { CommandJournal, JournalError } from './command_journal.ts';

const account = '00000000-0000-4000-8000-000000000001';
const otherAccount = '00000000-0000-4000-8000-000000000002';
const generation = '00000000-0000-4000-8000-000000000003';
function fixture(t: {after: (fn: () => void) => void}) {
  const dir = mkdtempSync(join(tmpdir(),'synthetic-wa-journal-'));
  const path = join(dir,'journal'); writeFileSync(path,'');
  t.after(() => rmSync(dir,{recursive:true,force:true}));
  return path;
}

test('revocation survives restart, rejects stale boots and remains scoped to account', async t => {
  const path = fixture(t); const first = new CommandJournal(path); const boot = first.boot;
  let closed = 0;
  await first.revoke(account,generation,boot,async () => { closed++; });
  await first.revoke(account,generation,boot,async () => { closed++; });
  assert.equal(closed,2);
  assert.equal(readFileSync(path,'utf8').trim().split('\n').length,1);
  await assert.rejects(first.start(account,generation,boot,async () => {}),JournalError);
  first.close();
  const next = new CommandJournal(path);
  await assert.rejects(next.start(otherAccount,generation,boot,async () => {}),JournalError);
  await assert.rejects(next.start(account,generation,next.boot,async () => {}),JournalError);
  assert.equal(await next.start(otherAccount,generation,next.boot,async () => 'allowed'),'allowed');
  next.close();
});

test('unlink cannot pass a suspended socket open and refuses later starts', async t => {
  const journal = new CommandJournal(fixture(t));
  let resume!: () => void; let entered!: () => void;
  const gate = new Promise<void>(resolve => { resume = resolve; });
  const started = new Promise<void>(resolve => { entered = resolve; });
  let closed = false;
  const start = journal.start(account,generation,journal.boot,async () => { entered(); await gate; });
  await started;
  const stop = journal.revoke(account,generation,journal.boot,async () => { closed = true; });
  await Promise.resolve(); assert.equal(closed,false);
  resume(); await start; await stop; assert.equal(closed,true);
  await assert.rejects(journal.start(account,generation,journal.boot,async () => {}),JournalError);
  journal.close();
});

test('torn or tampered journal fails closed on restart', async t => {
  const path = fixture(t); const journal = new CommandJournal(path);
  await journal.revoke(account,generation,journal.boot,async () => {}); journal.close();
  writeFileSync(path,'{"account":"partial"}');
  assert.throws(() => new CommandJournal(path),JournalError);
});

test('failed socket closure remains revoked and retryable', async t => {
  const journal = new CommandJournal(fixture(t));
  await assert.rejects(journal.revoke(account,generation,journal.boot,async () => { throw new Error('close_failed'); }));
  await assert.rejects(journal.start(account,generation,journal.boot,async () => {}),JournalError);
  assert.equal(await journal.revoke(account,generation,journal.boot,async () => 'closed'),'closed');
  journal.close();
});
