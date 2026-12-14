# Tailscale lifecycle broker

This standalone Go child process, run by the parent worker, owns one tsnet server
for one user, organization context and connection. The parent must not share the
process or its node state across organizations. The broker uses a custom
in-memory ipn.StateStore; every state update is sent to the parent and WriteState
waits until the parent acknowledges persistence. The parent is responsible for
encrypting the snapshot with the owning vault identity.

The child process is intended to run inside its dedicated worker. It uses
Tailscale userspace networking, with no TUN device, application listener, Loopback API,
SOCKS5 endpoint, arbitrary dial RPC or API-wide proxy. It exposes only the
private stdin/stdout JSON-lines protocol described below. The parent should
continue to enforce per-user, per-organization and per-connection lifecycle
limits.

## Pinned toolchain

The tailscale.com dependency is pinned to v1.104.7 and the module requires Go
1.27.4. Docker pins its build-stage toolchain to Go 1.27.4.

## Protocol

The first stdin line is a strict v1 start frame:

~~~json
{"version":1,"type":"start","connection_id":"123e4567-e89b-12d3-a456-426614174000","hostname":"broker-1","mode":"enroll","state":{}}
~~~

State is a map from Tailscale state keys to standard base64 values. The broker
accepts at most 1 MiB per line, 256 keys, 256 bytes per key and 512 KiB of
decoded state. Initial state never goes to a local persistent store.

Each subsequent parent line is exactly one of:

~~~json
{"type":"heartbeat"}
{"type":"ack","sequence":1}
{"type":"stop"}
~~~

An acknowledgement may also include ok:false or a non-empty error to refuse
persistence. Any refused, mismatched or missing acknowledgement fails closed.
The parent sends heartbeats every 3 seconds, including during graceful shutdown
after `stop`. The child terminates if it receives no heartbeat for 8 seconds,
leaving margin below the parent's 15-second lease. State acknowledgements must
arrive within 5 seconds. EOF and malformed or oversized frames close the node.

Status and error events contain only sanitized DTOs and fixed codes. State events
carry the base64 private node state to the parent so the parent can encrypt it
with the owning vault identity. No protocol event includes public keys, user
profiles, peer API URLs, provider error text or diagnostics. An auth_url is
included only when it is an HTTPS URL on the exact host login.tailscale.com,
uses the default port or 443, has a path beginning `/a/`, contains only
printable ASCII, and is at most 4096 bytes; userinfo and fragments are rejected.

Enroll starts Tailscale's interactive login flow only when backend status is
NeedsLogin. A restored identity in Starting, Stopped or another transitional
state is allowed to resume without prompting for a new login. Enrollment
completes when status reports Running with both a stable node ID and tailnet
identity, or after 10 minutes. Status polls for 20 seconds. Logout attempts local tsnet
logout, but a successful local logout is not evidence that the remote device
was deleted from the tailnet. The product must retain manual/provider-side
cleanup state where removal is required.

## HTTP mode

`mode` `http` restores an enrolled node and calls one pinned HTTP/HTTPS
service for a shared network target (#485). The start frame adds `http` with
`peer_id`, `scheme` (`http` or `https`), `port` and `path_prefix`, fixed for
the life of the process. The broker dials that port on a Tailscale address
the live netmap gives that peer - rechecked before every request - and no
frame can name another destination, scheme or port. HTTPS verifies against
the system roots with the peer's netmap DNS name as `ServerName`; there is
no insecure fallback.

After `http_ready` the parent sends one request at a time:

~~~json
{"type":"http_request","id":1,"method":"POST","path":"/api/items","headers":{"Content-Type":"application/json"},"body_b64":"e30=","max_bytes":262144}
~~~

The path must stay under `path_prefix` (no absolute URL, protocol-relative
path, backslash or dot segment); the method is `GET` or `POST`; caller
headers pass through except hop-by-hop, `Host` and `Content-Length`; the
body is capped at 256 KiB and the answer at 1 MiB. Answers are one
`http_response` frame (status and bounded headers, `Set-Cookie` dropped),
`data` frames, then `done` - `truncated` when the cap cut the body - or one
`failed` frame with `unreachable`, `tls_failed`, `timeout` or `io_failed`.
Redirects are returned, never followed.

## SMB mode

`mode` `smb` restores an enrolled node and reads one SMB share for a knowledge
source. The start frame adds `smb` with `peer_id`, `share`,
`username`, `password` and `domain`; credentials travel only on stdin. The broker
dials port 445 on a Tailscale address that the live netmap gives that peer, and
no frame can name another destination.

After `smb_ready` the parent sends one request at a time:

~~~json
{"type":"list","id":1,"path":"folder"}
{"type":"read","id":2,"path":"folder/file.pdf","max_bytes":52428800}
~~~

Answers are `entries` or `data` frames followed by `done`, or one `failed` frame
with `refused`, `not_found`, `too_large` or `io_failed`. A `done` with
`truncated` means the listing is partial. Session errors are
`peer_unavailable`, `smb_unreachable`, `smb_refused`, `smb_multiple_shares`,
`smb_share_boundary_unverified`, `smb_writable_account` and `smb_write_check_failed`.

The share adapter has only list, stat and read operations. Every path component
is checked and a reported reparse point (symlink, junction, DFS link) is refused.
These link checks are best effort; the server can omit reparse attributes. DFS
referrals are not followed.

SMB2 CREATE has no parent-directory handle field, so child opens remain
share-relative wire paths. The broker retains each checked ancestor handle and
opens it and the final file with `FILE_OPEN_REPARSE_POINT`, read-only access,
and `FILE_SHARE_READ` only. It checks the final file's attributes and file ID
around each read. Directory names are reopened and matched to retained
baselines at open, after each 8 MiB read interval and at EOF. Listings recheck
before returning entries. Handles are bounded and released at the end of each
request, including failed resolution.

The whole share is the confinement unit. Prefix configuration is rejected.
Use a dedicated NAS account with read-only ACLs throughout that share and no
access to other shares. Samba must use `wide links = no`. The server/account
boundary provides confinement; client-side link checks cannot guarantee it.
The adversarial Samba fixture previously resolved links without reporting them
despite `FILE_OPEN_REPARSE_POINT`. See `third_party-go-smb2/PATCHES.md`.

Connect admission lists browseable shares and refuses unless the configured
share is the sole result. This check cannot see hidden shares; the dedicated
account's ACLs must allow only this share and provide the real confinement
boundary. It first verifies root read access, then probes
mutation rights on the existing root with `FILE_OPEN` only, never creating or
writing a file. Available write rights or inconclusive checks fail closed.
Hidden-share access and descendant read-only ACLs still require operator setup;
root denial and enumeration cannot prove those server properties.

`testdata/samba/run.sh` runs the adapter against a disposable Samba container;
it needs Docker and is not part of `go test ./...`. CI runs it as a separate,
10-minute-limited job on broker-path changes.

## Local checks

Tests use fake node implementations and protocol pipes; they do not enroll a
device, use provider credentials or access a live tailnet.

The broker build uses Tailscale's source-defined `ts_omit_webclient` tag. The
broker does not expose Tailscale's web UI, and this tag removes the embedded
web-client assets and their `web-client-prebuilt` module from the target build.
The module remains in Tailscale's full `go.mod` dependency graph.

From this directory, use the pinned Go toolchain in a fresh PowerShell session.
The build below produces the Linux/amd64 deployment binary. Clear the cross-build
target before running the collector itself on the host; its arguments select the
deployment target for the inventory.

~~~powershell
go test -tags=ts_omit_webclient ./...
go vet -tags=ts_omit_webclient ./...
$env:CGO_ENABLED = "0"
$env:GOOS = "linux"
$env:GOARCH = "amd64"
go build -tags=ts_omit_webclient -o t3os-tailscale-broker .
Remove-Item Env:GOOS, Env:GOARCH
go run ./tools/license_inventory.go -tags=ts_omit_webclient -goos linux -goarch amd64 -output licenses
Remove-Item Env:CGO_ENABLED
~~~

The license inventory command writes `THIRD_PARTY_NOTICES.md`, copies
recognized dependency license and notice texts under `dependency_licenses/`,
and includes the Go distribution and standard-library vendored notices under
`go-toolchain/` inside the selected output directory. Pass the same GOOS and
GOARCH as the broker build so the report records the runtime dependency
closure for that target. It exits unsuccessfully when a runtime module has no
recognized license or notice file, after writing the report for manual review.
This inventory is not a complete legal audit.
