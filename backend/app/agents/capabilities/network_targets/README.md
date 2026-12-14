# Network targets

Call a shared network target (#485): an HTTP, HTTPS or MCP service on a
device of the organization's Tailscale connection, named and shared by an
administrator at `use` or `edit`.

The binding names the targets (`target_ids`, at most 20); the model names one
of those, a method, a path inside the target's pinned prefix and a body. It
never names a host, port or scheme. Every call re-admits the member the run
acts for - organization switch, `networks:use` on the target and its
connection, the `request` action, the device still on the connection - and
is audited as `network_target.request` without its path, headers or body.

The capability builds to nothing when no target is bound or the organization
has not turned Tailscale on (the runner resolves that into
`network_targets_enabled`; a builder cannot ask the database).

`network_request` is side-effecting and not read-only - a `POST` may change
the far side - and `always_requires_approval`: reaching inside the private
network is exactly the call a person should see first, and a binding cannot
waive that. An MCP target takes `POST` with a JSON-RPC body through the same
pinned client; redirects are returned, never followed.
