# Private callback service: inert wiring template

This is a design template, not a Compose file or an activation instruction. The offline generator is not included by any Compose file and cannot start services. Source activation gates remain off. No image, host address, port, network, certificate or production environment value is supplied here.

## Required inputs and checks before any executable configuration

- One immutable backend image reference of the form `<repository>@sha256:<64 lowercase hex characters>`. The offline validator accepts a conservative subset with an explicit registry (a dotted hostname, localhost, or host with port), repository path, and digest; it checks syntax and equality, but does not bind or inspect running services; the current main service uses a tag.
- An explicitly identified database network and an explicitly identified private callback network, with reviewed non-overlapping private subnet, private backend address and proxy listener port. The offline validator rejects malformed, non-RFC1918, overlapping or inconsistent addresses and subnets; actual network isolation needs separate verification. A network name or an `internal` declaration alone is not isolation evidence.
- Reviewed backend environment references and database identity, plus an independently reviewed mTLS proxy image pinned by digest, configuration and certificate file references. Never put credential values in this template. The proxy must authenticate bridge clients and bind only the specified private address. Neither its image nor config is specified or verified here.
- A dedicated backend loopback listener port and a proxy listener port, both explicit, distinct where they share a namespace, and within 1–65535. No published ports, ingress labels, or wildcard proxy bind.
- A measured database connection budget, migration/recovery plan, historical nonzero boot-ID reuse protection, authenticated trust boundaries and independent review. Reject missing or untrusted evidence. Zero-ID rejection does not prevent nonzero ID reuse.

## Intended dependency graph, pending implementation

```text
healthy db + successful migrate
             ↓
private backend, same pinned image as main
  uvicorn app.whatsapp_private:app on 127.0.0.1:<backend-port>
  --no-proxy-headers; database network + private callback network
             ↓ healthy backend (probe and semantics still to be designed)
reviewed L2 mTLS proxy, sharing private backend network namespace
  binds <private-address>:<proxy-port>, forwards to loopback backend
```

The proxy shares the backend namespace so the backend sees a loopback peer; it must not bind on the database network or expose a host port. Future implementation must account for the difference between startup ordering and continuing health: a Compose dependency does not itself stop an already running proxy if backend health later fails.

## Offline overlay generator

`private_service_overlay.py` returns an opt-in Compose mapping or JSON text after validation. It does not read inputs from disk, write output, execute Compose or activate services. The proxy config file is an explicit absolute path; no credentials belong in the mapping. The private backend uses the same `./backend/.env` reference and production database host/environment overrides as the production base migration and main service; an arbitrary private environment file is rejected as an unknown input. The caller must handle the mapping privately because it contains file references and infrastructure details. The overlay supplies no ports or ingress labels. It targets the production Compose base, which provides `db`, `migrate`, `app` and `worker`, and that `db` is already on the specified external database network. Operators must verify that the base and overlay resolve the shared environment reference and `db` hostname to the intended file and database, including the declared database address. Later Compose overrides or environment changes can invalidate this contract and need separate review. Alembic may use a separate migration URL from the shared environment, so shared inputs do not prove that the migration target and application database are identical; verify their identity without disclosing connection strings. The existing app's ports are unchanged. The proxy config must use `/run/whatsapp-proxy/config`, `ca`, `cert`, and `key` as mounted; its image must be independently reviewed to load them and bind only the private address and port. The generator cannot verify this contract, network topology, or the image's behavior. Its TCP health probe proves only that a loopback listener accepted a connection. These are review gates, not established properties.

## Explicitly unimplemented

The standalone `private_service_config.py` validates a complete explicit mapping without reading files or printing values. It is not integrated into a launcher. There is no verified proxy configuration, backend application-readiness endpoint, runtime image attestation, network verification or activation mechanism in this template. The backend's existing loopback check does not authenticate a local process. Even a future validator cannot establish proxy behavior or actual network policy merely by checking configuration strings; independent deployment and negative-connectivity evidence are required. No runtime, test, build or live state is asserted. Preserve all existing holds and migration history.

## Local VM image mode

Explicit `image_mode: local-vm` accepts only exact `sha256:<64 lowercase hex>` local image IDs for both backend references; they must match. The generator adds `pull_policy: never` to app, migrate, worker and private backend. Registry digest mode remains the default. Before applying an overlay, the authorized operator must run `python3 integrations/whatsapp-bridge/inspect_local_image.py <exact-image-id>` on the target VM and confirm the same ID is used by every backend service. The helper is read-only and fails if Docker cannot inspect the exact ID; generator validation does not inspect Docker or prove image provenance. Never use a tag as a local identity or permit Compose to pull it. The HAProxy image remains an independently reviewed registry digest, not a local ID. This is a partial overlay; [HAPROXY-DRAFT.md](HAPROXY-DRAFT.md) records the still-missing second direction and other activation gates.
