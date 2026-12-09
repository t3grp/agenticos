# Private mTLS proxy draft: NOT deployable

Both proxies are separate sidecars with distinct network namespaces and identities. Substitute only independently reviewed non-secret addresses, ports and file references; no certificate, key, network or image is provisioned here. The HAProxy image and immutable digest require Security review. These sketches are not included by Compose and must not be used until configuration syntax, isolation, IP SAN verification and peer authorization are reviewed for the chosen HAProxy version.

## Bridge to private backend

```text
frontend callback_in
  bind <callback-private-ip>:<callback-tls-port> ssl crt <backend-server-pem> ca-file <bridge-client-ca> verify required
  default_backend callback_loopback
backend callback_loopback
  server private_backend 127.0.0.1:<private-backend-port>
```

The proxy shares the private backend namespace. The backend listens on loopback; the proxy binds only the selected callback-network address. The bridge connects to HTTPS using the same private IP and a server certificate containing that IP as an IP SAN. Its existing client variables are `WHATSAPP_BACKEND_PRIVATE_IP`, `WHATSAPP_BACKEND_CA_FILE`, `WHATSAPP_BACKEND_CLIENT_CERT_FILE`, `WHATSAPP_BACKEND_CLIENT_KEY_FILE`, and `BACKEND_URL`. HAProxy must restrict authenticated client certificates to the intended bridge, not merely trust any certificate in a broadly shared CA.

## Backend to bridge

```text
frontend control_in
  bind <control-private-ip>:<control-tls-port> ssl crt <bridge-server-pem> ca-file <backend-client-ca> verify required
  default_backend control_loopback
backend control_loopback
  server bridge 127.0.0.1:<bridge-control-port>
```

The proxy shares the bridge namespace; the bridge listens on loopback. Backend configuration uses `WHATSAPP_PERSONAL_BRIDGE_CA_FILE`, `WHATSAPP_PERSONAL_BRIDGE_CLIENT_CERT_FILE`, `WHATSAPP_PERSONAL_BRIDGE_CLIENT_KEY_FILE`, and the configured bridge HTTPS URL. The server certificate must match that URL's identity. Restrict authenticated client certificates to the intended backend. No host port or public router is allowed in either direction.

## Unresolved inputs and release constraints

- Actual networks, non-overlapping subnets, listener IPs/ports, HAProxy image digest and version, CA trust and narrowly scoped certificate identities, private file mounts, and access permissions.
- An executable Compose delta encoding both namespace-sharing pairs and their networks; protected lock/journal inode identity and one owner on the same host; exact database/schema identity; no exposed router.
- Explicit peer certificate identity checks in HAProxy beyond `verify required`, IP SAN and hostname verification by both clients, startup and failure behavior, boot/registration fences and independently reviewed configuration. The sketches do not satisfy these requirements.
- Existing source hard-disables registration, callback intake, bridge start and recovery. No configuration change can activate it. Local image mode uses exact inspected image IDs with pull policy `never`; `inspect_local_image.py` is a read-only preflight and its result is not deploy authorization. Keep all activation gates off.
