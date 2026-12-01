# Controlled SMB knowledge-source acceptance

Creating, cloning, updating or manually syncing a source requires organization-wide `secrets:edit` (Admin or Owner), plus the existing collection/knowledge-base write access and `networks:use` for the selected connection.

The whole SMB share is the confinement unit. Use a dedicated NAS account with read-only ACLs throughout that share and no access to other shares. Confirm Samba `wide links = no` (the default). The account ACLs enforce this boundary; client-side reparse-point checks are best effort only. Do not use folder prefixes as access controls. Create a separate share when you need a smaller source.

Admission requires the configured share to be the sole browseable share returned by the server and denies accounts with available mutation rights on the existing share root. The check only sees browseable shares; it cannot detect hidden shares or prove access is denied to them. The real boundary is a dedicated NAS account whose ACLs allow only the configured share. The probe uses `FILE_OPEN` only, without creating or writing a file. Enumeration failure or an inconclusive probe fails closed. Root denial does not prove descendant ACLs. Verify those account permissions on the server before connecting.

Samba's default is `wide links = no`; verify it remains disabled. Keep the configured share read-only. Browse visibility is only a connect-time warning check and must not be changed globally as an access control. Hiding a share does not remove access to it; the dedicated account ACLs must allow only the configured share.

The earlier adversarial Samba fixture with `wide links = yes` hid both file and directory links despite `FILE_OPEN_REPARSE_POINT`. Retained handles and CREATE/QUERY attributes did not establish confinement. That result motivates the server/account contract; do not report it as proof of client-side link isolation. Controlled acceptance remains required before enablement.

Protocol and server references: [SMB2 CREATE request and FILE_OPEN](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-smb2/e8fb45c1-a03d-44ca-b7ae-47385cfd7997) and [Samba share and link settings](https://www.samba.org/samba/docs/current/man-html/smb.conf.5). Browse visibility is not an access-control substitute.

This runbook describes a future authorized test. Implementing the connector does not authorize environment changes or account operations. Use synthetic documents, a disposable SMB share and an explicitly authorized test tailnet. Do not use client data or production accounts.

## Configuration

Build the matching API and worker image from `backend/Dockerfile`. The image installs the broker at `/app/bin/t3os-tailscale-broker`; native builds must use the tagged build and license-inventory commands in `integrations/tailscale-broker/README.md`. Apply the current migration chain, including `0377_smb_source_binding.py`. Rehearse upgrade and downgrade against a disposable database first.

Configure the API and the network worker with these settings during an approved enablement window:

```dotenv
TAILSCALE_ENABLED=true
TAILSCALE_BROKER_PATH=/app/bin/t3os-tailscale-broker
```

A dedicated network worker uses:

```dotenv
WORKER_POOLS=network,ingest
WORKER_NETWORK_CONCURRENCY=2
```

Keep another worker with `WORKER_POOLS=agent,eval,system,workflow` so scheduling, workflows and connection cleanup continue. A combined worker instead uses `WORKER_POOLS=agent,eval,ingest,system,workflow,network`. Run the existing worker entrypoint, `python -m app.worker`, using the deployment's existing database and Vault configuration. SMB syncs run in supervised ingest child processes with `WORKER_INGEST_MEMORY_MB` (default 1536) and the existing child recycling limit; network enrollment/status jobs stay in process. Do not introduce shared Tailscale state, auth keys, host capabilities or a TUN device.

The `system` pool dispatches due sources. SMB jobs run in `ingest`, while `network` executes connection enrollment and status. The selected node must reach the test server on TCP 445 through the tailnet policy. No public SMB listener or application proxy is required. Broker availability on the API does not prove that a network worker is healthy.

## Acceptance

1. Enroll an organization connection through Devices & networks. Complete device approval in the authorized test account. Refresh its device snapshot.
2. Store a test server account as a File share account in the organization Vault. Verify read-only ACLs throughout the configured share, ACL denial for every other share and Samba `wide links = no`. Connect checks enumerate browseable shares only; hidden shares are not evidence of denied access. Create a Network share (Tailscale) source using that credential, the organization connection ID, selected peer ID, one whole share. The selected device identifies the host; reads start at its share root and prefix configuration is rejected.
3. Use Sync now. Confirm a known synthetic document can be searched. Run again and confirm unchanged files do not transfer or embed again. Change, rename and delete documents; verify content replacement and deletion propagation. Test Unicode filenames and equal basenames in different folders.
4. Confirm default and configured skip globs. Test an oversized file and a listing beyond the bounds. Confirm traversal and DFS paths are refused, reported reparse points are rejected, and the server blocks links outside the share. Links within the share remain inside the boundary. Confirm a second browseable share, writable root, missing share and enumeration/probe errors refuse connection. An incomplete listing must not remove existing documents.
5. Pause and revoke the connection during a sync. Confirm reads stop and status reports failure. Remove the binding member's network permission; confirm manual and scheduled sync refuse. Verify cross-tenant and personal connection IDs fail. Observe the 1440-minute schedule or use a shorter interval only in the authorized test configuration.

Record image SHA, migration result, queue pool, test outcomes, transferred-byte counts and elapsed time. Keep credential values, private frames and provider login URLs out of evidence. Never infer live acceptance from unit tests.

## Disable and cleanup

Pause the source before withdrawing its connection. Revoke the test connection and complete local cleanup, then remove the inactive device through the test account's administration interface. Provider deletion remains a manual step. Remove the synthetic source, Vault credential and test documents through their normal controls.

To stop new network use, set `TAILSCALE_ENABLED=false` on the affected API and workers and restart them through the deployment's approved procedure. Keep the `system` worker for cleanup. Retain the database and Vault together. Do not force a downgrade with live network jobs, retained identities or SMB bindings; use a reviewed forward fix or a coordinated restore.
