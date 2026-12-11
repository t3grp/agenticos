# Personal WhatsApp bridge

The bridge and backend callbacks are under development. The user-facing consent and linking flow, complete unlink, outbound delivery, and deployment wiring are not complete. Do not deploy, activate, or connect a real account until those pieces and a separate real-number go are complete.

`WHATSAPP_PERSONAL_BRIDGE_ENABLED` defaults to false. Merging this code does not authorize activation. Before activation, resolve and independently review these gates:

- Narrow broad admission locks and verify their concurrency and latency behavior; serialize the provisioning `existing()` check against competing requests.
- Define and verify recovery for disconnected and error sessions without reactivating a revoked generation.
- Replace or explicitly mitigate the deployment-wide static bearer and replay exposure; protect decrypted credentials returned by the sessions endpoint.
- Prove that the public router cannot expose the private bridge boundary, including network isolation and transport protection.
- Complete consent, unlink and outbound delivery, and obtain a separate real-number go.

This internal Node 24 service connects one Baileys 7.0.0 socket per linked account. This directory is the repository's GPL-3.0-only exception; the rest of the repository remains Apache-2.0. The Python backend communicates with the separate bridge process over HTTP only.

Startup requires Python 3 and `WHATSAPP_BRIDGE_LOCK_PATH` naming a pre-created root-owned regular file in root-owned directories on local ext, XFS or Btrfs storage. The bridge runs as a non-root user and holds an exclusive kernel lock on that inode for its entire lifetime; the file and its parents must not be replaced. A locked, missing, unsafe or nonlocal path fails closed. Deployment must independently prove that every possible bridge container on the single host sees the same inode and that no other host can start the bridge. This does not yet prove durable generation fencing or permit activation.

The bridge also requires `WHATSAPP_BRIDGE_JOURNAL_PATH` to name a pre-created root-owned journal on the same local filesystem as the lock, in protected root-owned directories. Grant the non-root bridge group read/write access to the journal. It records only account IDs, generations and revocations; credentials remain encrypted in the backend. A malformed, incomplete or unavailable journal fails closed. Remote device removal remains unconfirmed.

Set `BACKEND_URL` to the backend's internal origin. Configure independent file secrets via `WHATSAPP_BRIDGE_CONTROL_SECRET_FILE` and `WHATSAPP_BRIDGE_CALLBACK_SECRET_FILE` (at least 32 bytes each). The API and worker need control only; the private service and bridge need both because the private service verifies forwarded control requests and bridge callbacks. Run `bun install --production --frozen-lockfile` and `bun run start` in this directory; the runtime is Node 24. The control listener accepts only loopback binds (`127.0.0.1` or `::1`); `WHATSAPP_BRIDGE_PORT` changes its port. A local TLS proxy and independently verified private network are required for cross-host access. The callback router is not mounted on the public backend. Run `uvicorn app.whatsapp_private:app --host 127.0.0.1 --no-proxy-headers` behind a local, mutually authenticated TLS proxy; independently verify the proxy and its private network before activation. Callbacks are hard-disabled until boot registration and database effects share an atomic fence; signed one-use IDs are stored in PostgreSQL. Signed boot and control requests use the same PostgreSQL replay store. Startup registration and callbacks are hard-disabled until the boot fence receives independent review. The boot registry is a fencing epoch, not proof that a process is alive; externally ambiguous operations remain pending. Each reservation removes up to 256 expired IDs under a shared database lock; this has not been runtime-verified. Replay protection remains incomplete. Supervise the process with restart on failure.


The backend bridge client requires `WHATSAPP_PERSONAL_BRIDGE_CA_FILE`, `WHATSAPP_PERSONAL_BRIDGE_CLIENT_CERT_FILE`, and `WHATSAPP_PERSONAL_BRIDGE_CLIENT_KEY_FILE` as runtime file references. The bridge requires `WHATSAPP_BACKEND_PRIVATE_IP`, `WHATSAPP_BACKEND_CA_FILE`, `WHATSAPP_BACKEND_CLIENT_CERT_FILE`, and `WHATSAPP_BACKEND_CLIENT_KEY_FILE`. The backend origin must be HTTPS with that exact private IPv4 address in the server certificate's IP SAN. Both clients verify the certificate chain and hostname; missing or invalid configuration fails closed. IPv6 and DNS origins are not supported by this bridge transport. Provisioning identities and proving the proxy boundary remain separate infrastructure work.

Start and reconciliation are disabled until activation is explicitly approved. The backend encrypts each account's device credentials. The bridge keeps transient socket state and a bounded contact list in memory. A user-facing pairing and unlink flow is still needed. If a device is offline, WhatsApp's Linked devices screen can remove it.

Pairing codes are single-read and short-lived. If one is consumed or expires, wait for the next code; an uncertain callback or an older unguarded pairing attempt may instead require canceling pairing and completing the existing cleanup flow before starting again. Cleanup can remain pending and must not be presented as complete until its local closure proof is recorded. Do not start a replacement generation by bypassing cleanup. Previously linked credentials and old callback writers must remain fenced.

Migrations 0416 and 0417 protect pairing history. Their downgrade guards refuse removal when guarded accounts or nonzero sequence history exist, respectively. Older callback writers do not enforce these guards: keep them stopped. Rollback requires a reviewed source rebuild compatible with the actual schema, a required backup, and an independently reviewed recovery plan; neither an image rebuild nor a downgrade alone proves safe data recovery.

Baileys' supported logout call sends a remove-device request and closes the local socket, but it does not expose a separate WhatsApp acknowledgment that the linked device was removed. The bridge therefore returns HTTP 202 with {"state":"pending"} for logout attempts; request_sent only means the local socket write completed, not that remote removal was confirmed. A missing in-memory session or Baileys' local logged-out event is never confirmation. The backend may retry the same account generation with its encrypted cleanup snapshot after a bridge restart. Keep that minimum encrypted snapshot while logout is pending. Local erasure remains unavailable until durable revocation and local socket closure are proven; direct the user to WhatsApp's Linked devices screen for remote removal. Do not present a pending result as a completed logout.

Staging unlink is best-effort: a process paused after its last authorization check may still handle or send a message after unlink before it resumes and stops. A backend generation check fences database intake, but does not confirm that WhatsApp removed the device or retract a send already authorized at the bridge. Ask users to remove the device in WhatsApp's Linked devices screen. Do not promise a fixed time limit for the effect of a paused process.

Only new direct text in Message yourself and selected contacts reaches the backend. The bridge paces replies and requires an admitted inbound chat; backend reply transport is not yet available. Unselected contacts, group messages, history, broadcasts, and media are ignored. The service never logs credentials, phone numbers, QR data, or messages.

Linking gives the server a device session with full WhatsApp access. The unofficial protocol violates WhatsApp's terms, can result in a number ban, and may stop working when WhatsApp changes. Run `bun test bridge.test.ts` with mocked sockets. Real-number staging requires separate approval.

The merge-queue backend shard also runs `bash scripts/ci-whatsapp-ownership.sh`
in its disposable runner. It checks standalone inode/socket rejection and the
three PostgreSQL-backed synthetic mTLS ownership, replay and restart scenarios;
the script fails if any of those scenarios is skipped. It requires the shard's
PostgreSQL service, Node 24, Bun-installed bridge dependencies and OpenSSL.


### Staging credential renewal

The keeper health check rotates the full credential set when a certificate has less than seven days left. It then reports unhealthy until a coordinated restart. Stop the personal bridge, both proxies, the private service, and API/worker before restarting the keeper; then start the keeper, proxies, private service, API/worker, and bridge using the new files. Confirm keeper health and bridge registration. Existing `secret` mounts must be replaced with `control-secret` and `callback-secret` files and the two matching environment names before this change is deployed. For the first upgrade from the old single-secret layout, stop those consumers and recreate only the six credential tmpfs mounts before starting the new keeper; preserve the bridge state volume, lock, and journal. Rotate all components together; do not mix old and new configurations. If `rotation-in-progress` remains in the state volume, a rotation failed partway: stop the stack and investigate before replacing the credential set; do not remove the marker while consumers are running. No certificate or secret values belong in logs.

Expired cleanup snapshots are removed after the 30-day retry window even with the bridge disabled. If closure or remote logout was not proven, the cleanup is marked `manual_removal_required`; removing a snapshot does not prove the device logged out.
