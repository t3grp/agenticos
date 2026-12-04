# WhatsApp cleanup operation fence

The bridge owner row is locked before owner-access rows, account, cleanup and
operation rows. Admission first discovers the owner without a lock, then locks
owner access before the account and revalidates the account and generation.
A stop or
local-erase attempt records an operation ID, account, generation and owner epoch
in a committed transaction. No account or cleanup row lock is held during the
bridge request. The final transaction re-locks the owner and relevant rows and
checks the operation ID, generation and epoch before changing cleanup state.
The bridge control authorization checks the same operation before admitting stop.

A process crash, network error, timeout, lost response or owner-epoch change
leaves the operation pending or uncertain. Time cannot turn that state into
closure proof. Cleanup and the encrypted snapshot are retained while a stop
operation is unsettled. Each stop retry creates a separately fenced attempt;
old uncertain attempts remain evidence and prevent local erasure. A closure-only
erase retry reuses its operation ID within the same owner epoch; the journal
serializes duplicate proof requests. An unsettled erase fence blocks new stop
attempts until its outcome is reconciled. An independently
verified reconciliation procedure is still required to settle old uncertain
attempts without confusing them with a newer generation. There is deliberately
no expiry-based deletion of these operations.

The account queue serializes the bridge's authorization, journal validation and
socket admission. Backend DB locks are released before initiating bridge HTTP.
Callbacks take the owner row, then the domain rows, without waiting on the bridge
queue. A registered boot is a fencing epoch, not a process-liveness assertion.
Start, recovery, local erasure and registration remain disabled pending independent
review and verified ownership topology. No real-account result is implied.

Downgrade refuses unresolved cleanup operations, unexpired request IDs or a
registered owner. Clearing a registered owner requires separately verified
process termination and an approved operational procedure; no timeout supplies
that evidence. The migration round trip has not been run.
