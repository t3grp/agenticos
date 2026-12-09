"""Generate an opt-in Compose overlay as data; never start or inspect services.

The returned mapping is not deployment approval or evidence of isolation. The
caller is responsible for serializing it privately and explicitly selecting it.
"""

import json
from collections.abc import Mapping

from private_service_config import validate_private_service_config


def generate_private_service_overlay(config: Mapping[str, object]) -> dict:
    """Return a Compose overlay after syntactic validation, without doing I/O.

    The proxy image must be independently reviewed to load the mounted config
    and certificates. Health is a loopback TCP listener check, not an mTLS,
    migration, network, or application-readiness proof. The base Compose must
    be the unmodified production base, with healthy db and migrate services,
    shared ./backend/.env and db connected to the named network.
    The db hostname matches the production migration configuration; its actual
    resolution and address remain a separate verification gate.
    """
    # Copy before validating so generation uses the same ordinary snapshot.
    if not isinstance(config, Mapping):
        raise ValueError("Invalid configuration fields")
    snapshot = dict(config)
    validate_private_service_config(snapshot)
    backend_port = snapshot["backend_port"]
    private_service = "whatsapp-private-backend"
    def mount(source: object, target: str) -> dict:
        return {"type": "bind", "source": source, "target": target, "read_only": True}
    overlay = {
        "services": {
            # Overlay is separately supplied; default Compose files stay untouched.
            "app": {"image": snapshot["main_backend_image"]},
            "migrate": {"image": snapshot["main_backend_image"]},
            "worker": {"image": snapshot["main_backend_image"]},
            private_service: {
                "profiles": ["whatsapp-private"],
                "image": snapshot["private_backend_image"],
                "command": ["uvicorn", "app.whatsapp_private:app", "--host", "127.0.0.1", "--port", str(backend_port), "--no-proxy-headers", "--lifespan", "on"],
                "env_file": ["./backend/.env"],
                "environment": {"POSTGRES_HOST": "db", "REDIS_HOST": "redis", "ENVIRONMENT": "production", "DEBUG": "false"},
                "depends_on": {
                    "db": {"condition": "service_healthy"},
                    "migrate": {"condition": "service_completed_successfully"},
                },
                "networks": {
                    "wa-database": {},
                    "wa-callback": {"ipv4_address": snapshot["callback_address"]},
                },
                "healthcheck": {
                    "test": ["CMD", "python", "-c", "import socket; socket.create_connection(('127.0.0.1', " + str(backend_port) + "), timeout=2).close()"],
                    "interval": "10s", "timeout": "3s", "retries": 3,
                },
            },
            "whatsapp-private-proxy": {
                "profiles": ["whatsapp-private"],
                "image": snapshot["proxy_image"],
                "network_mode": "service:" + private_service,
                "environment": {
                    "WHATSAPP_PROXY_BIND_ADDRESS": snapshot["callback_address"],
                    "WHATSAPP_PROXY_BIND_PORT": str(snapshot["proxy_port"]),
                    "WHATSAPP_PROXY_UPSTREAM_PORT": str(backend_port),
                    "WHATSAPP_PROXY_CONFIG": "/run/whatsapp-proxy/config",
                    "WHATSAPP_PROXY_CA": "/run/whatsapp-proxy/ca",
                    "WHATSAPP_PROXY_CERT": "/run/whatsapp-proxy/cert",
                    "WHATSAPP_PROXY_KEY": "/run/whatsapp-proxy/key",
                },
                "depends_on": {private_service: {"condition": "service_healthy"}},
                "volumes": [
                    mount(snapshot["proxy_config_file"], "/run/whatsapp-proxy/config"),
                    mount(snapshot["proxy_ca_file"], "/run/whatsapp-proxy/ca"),
                    mount(snapshot["proxy_cert_file"], "/run/whatsapp-proxy/cert"),
                    mount(snapshot["proxy_key_file"], "/run/whatsapp-proxy/key"),
                ],
            },
        },
        "networks": {
            "wa-database": {"external": True, "name": snapshot["database_network"]},
            "wa-callback": {"external": True, "name": snapshot["callback_network"]},
        },
    }
    if snapshot.get("image_mode", "registry") == "local-vm":
        for service in ("app", "migrate", "worker", private_service):
            overlay["services"][service]["pull_policy"] = "never"
    return overlay


def render_private_service_overlay(config: Mapping[str, object]) -> str:
    """Return JSON (a Compose-supported YAML subset); do not print or write it."""
    return json.dumps(generate_private_service_overlay(config), sort_keys=True, indent=2) + "\n"
