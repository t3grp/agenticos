# Personal WhatsApp bridge

This is the first implementation slice: it adds the isolated bridge process, its HTTP contract, and mocked-socket tests. The backend routes, account-linking flow, authorization checks, and deployment wiring are not implemented yet. Do not deploy it or connect a real account until those pieces and a separate real-number go are complete.

This internal Node 24 service connects one Baileys 7.0.0 socket per linked account. This directory is the repository's GPL-3.0-only exception; the rest of the repository remains Apache-2.0. The Python backend communicates with the separate bridge process over HTTP only.

Set `BACKEND_URL` to the backend's internal origin. Provide the same per-deployment `WHATSAPP_BRIDGE_SHARED_SECRET` (at least 32 bytes) to both services through the deployment secret manager. Run `bun install --production --frozen-lockfile` and `bun run start` in this directory; the runtime is Node 24. The default listener is `127.0.0.1:8098`. Set `WHATSAPP_BRIDGE_BIND` and `WHATSAPP_BRIDGE_PORT` when using a private service network. Keep the listener off public ingress and use a protected network or TLS between hosts. Supervise the process with restart on failure.

At startup the bridge restores active sessions from the backend. The backend encrypts each account's device credentials. The bridge keeps transient socket state and a bounded contact list in memory. Users pair by scanning the short-lived QR in Chat accounts. Unlink from Chat accounts to log the device out. If the device is offline, check WhatsApp's Linked devices screen and remove it there.

Only new direct text in Message yourself and selected contacts reaches the backend. Replies are paced and require an admitted inbound chat. Unselected contacts, group messages, history, broadcasts, and media are ignored. The service never logs credentials, phone numbers, QR data, or messages.

Linking gives the server a device session with full WhatsApp access. The unofficial protocol violates WhatsApp's terms, can result in a number ban, and may stop working when WhatsApp changes. Run `bun test bridge.test.ts` with mocked sockets. Real-number staging requires separate approval.
