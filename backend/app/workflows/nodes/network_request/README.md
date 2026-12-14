# network.request

One `GET` or `POST` to a shared network target (#485): an HTTP, HTTPS or MCP
service on a device of the organization's Tailscale connection, named and
shared by an administrator. The config pins the target; the destination -
peer, scheme, port, path prefix - is the target's, never the graph's. The
bound `path` must stay inside the prefix, redirects are returned rather than
followed, and the answer is truncated at `max_response_bytes` with
`truncated` saying so. An MCP target takes `POST`, so a JSON-RPC body passes
through the same pinned client.

The node appears only in organizations that turned Tailscale on. Publishing
checks the author may use the target (`networks:use` on the target and its
connection, the `request` action); a run re-admits its own principal, so a
target unshared after publishing refuses at run time with
`NETWORK_REQUEST_REFUSED`, and one that cannot be reached fails a `GET` as
retryable `NETWORK_TARGET_UNAVAILABLE` and leaves a `POST` uncertain - it may
have acted. Every call is audited as `network_target.request` without its
path, headers or body.
