// SPDX-License-Identifier: GPL-3.0-only
import { spawnSync } from 'node:child_process';

export function verifyOwnership() {
  const fd = Number(process.env.WHATSAPP_BRIDGE_OWNERSHIP_FD);
  if (!Number.isSafeInteger(fd) || fd < 3) throw new Error('ownership_unavailable');
  const check = spawnSync('python3',['process_ownership.py','verify','3'],{
    stdio:['ignore','ignore','ignore',fd], env:process.env
  });
  if (check.error || check.status !== 0) throw new Error('ownership_unavailable');
}

export function verifyJournal(journalFd: number) {
  const lockFd = Number(process.env.WHATSAPP_BRIDGE_OWNERSHIP_FD);
  if (!Number.isSafeInteger(lockFd) || lockFd < 3 || journalFd < 3 || journalFd === lockFd)
    throw new Error('ownership_unavailable');
  const check = spawnSync('python3',['process_ownership.py','verify-journal','3','4'],{
    stdio:['ignore','ignore','ignore',journalFd,lockFd],env:process.env
  });
  if (check.error || check.status !== 0) throw new Error('ownership_unavailable');
}
