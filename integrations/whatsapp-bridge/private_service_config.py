"""Offline syntax checks for a proposed private callback configuration.

This module does not read files, start services, or establish network isolation.
A successful validation is not authorization to activate the bridge.
"""

import ipaddress
import re
import unicodedata
from pathlib import PurePosixPath
from typing import Mapping


_IMAGE = re.compile(
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?"
    r"(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+@sha256:[0-9a-f]{64}"
)
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NETWORK_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
_LOCAL_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
_PRIVATE_RANGES = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_FIELDS = frozenset({
    "main_backend_image", "private_backend_image", "proxy_image",
    "database_network", "callback_network", "database_subnet", "callback_subnet",
    "database_address", "callback_address", "backend_port", "proxy_port",
    "proxy_ca_file", "proxy_cert_file", "proxy_key_file",
    "proxy_config_file",
})


def _image(value: object) -> bool:
    if not isinstance(value, str) or not _IMAGE.fullmatch(value):
        return False
    registry = value.split("/", 1)[0]
    if registry != "localhost" and "." not in registry and ":" not in registry:
        return False
    host, _, port = registry.partition(":")
    if len(host) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in host.split(".")):
        return False
    if port and not 1 <= int(port) <= 65535:
        return False
    return True


def _network(value: object) -> ipaddress.IPv4Network:
    if not isinstance(value, str):
        raise ValueError("Invalid private subnet")
    try:
        network = ipaddress.IPv4Network(value, strict=True)
    except ValueError:
        raise ValueError("Invalid private subnet") from None
    if not any(network.subnet_of(private) for private in _PRIVATE_RANGES) or network.prefixlen > 30:
        raise ValueError("Invalid private subnet")
    return network


def _address(value: object, network: ipaddress.IPv4Network) -> None:
    if not isinstance(value, str):
        raise ValueError("Invalid private address")
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        raise ValueError("Invalid private address") from None
    if address not in network or address in (network.network_address, network.broadcast_address):
        raise ValueError("Invalid private address")


def _file_reference(value: object) -> bool:
    if (not isinstance(value, str) or not value.startswith("/") or value.startswith("//")
            or "$" in value or any(unicodedata.category(char) == "Cc" for char in value)):
        return False
    path = PurePosixPath(value)
    return str(path) == value and value != "/" and ".." not in path.parts


def validate_private_service_config(config: Mapping[str, object]) -> None:
    """Reject malformed configuration; never treat acceptance as a runtime proof.

    Callers must supply the complete mapping. Certificate paths are only checked
    as references; their existence, contents, permissions and trust are unknown.
    Exceptions do not include input values.
    """
    if not isinstance(config, Mapping) or set(config) not in (_FIELDS, _FIELDS | {"image_mode"}):
        raise ValueError("Invalid configuration fields")
    mode = config.get("image_mode", "registry")
    if mode not in ("registry", "local-vm"):
        raise ValueError("Invalid image mode")
    backend_refs = (config["main_backend_image"], config["private_backend_image"])
    backend_valid = all(_image(value) for value in backend_refs) if mode == "registry" else all(
        isinstance(value, str) and _LOCAL_IMAGE.fullmatch(value) for value in backend_refs
    )
    if not backend_valid or not _image(config["proxy_image"]):
        raise ValueError("Invalid immutable image reference")
    if config["main_backend_image"] != config["private_backend_image"]:
        raise ValueError("Backend image references differ")
    names = (config["database_network"], config["callback_network"])
    if any(not isinstance(name, str) or not _NETWORK_NAME.fullmatch(name) for name in names) or names[0] == names[1]:
        raise ValueError("Invalid network names")
    database = _network(config["database_subnet"])
    callback = _network(config["callback_subnet"])
    if database.overlaps(callback):
        raise ValueError("Network subnets overlap")
    _address(config["database_address"], database)
    _address(config["callback_address"], callback)
    ports = (config["backend_port"], config["proxy_port"])
    if any(type(port) is not int or not 1 <= port <= 65535 for port in ports) or ports[0] == ports[1]:
        raise ValueError("Invalid listener ports")
    if not all(_file_reference(config[key]) for key in ("proxy_ca_file", "proxy_cert_file", "proxy_key_file", "proxy_config_file")):
        raise ValueError("Invalid certificate file reference")
