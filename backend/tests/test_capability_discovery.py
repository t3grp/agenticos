"""Discovery of capability packages outside `capabilities/` (#217).

A fork's capability used to mean editing the hard-coded import list in
`load_builtins` - a shared file every upstream sync then conflicted on. The
operator now names extra packages in `EXTRA_CAPABILITY_PACKAGES` and the
registry imports them beside the built-ins, through the same `@register`.

The packages here are written to a temporary directory, outside
`app/agents/capabilities/`, which is the whole point: nothing in this
repository names them except the setting.
"""

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.agents.capabilities import _registry
from app.agents.capabilities._registry import (
    DISCOVERED_CAPABILITY_IDS,
    REGISTRY,
    all_capabilities,
    get,
    load_builtins,
)
from app.core.config import settings

REGISTERING = '''
"""A capability package that lives outside this repository."""

from app.agents.capabilities._registry import register


@register(
    id="{capability_id}",
    name="Discovered",
    category="data",
    description="Registered by a package the operator named, not a built-in.",
    tools=(),
)
def _build(ctx):
    return None
'''


@pytest.fixture
def extra_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A directory on `sys.path` to write fake packages into, fully undone after.

    Registration is global and import is cached, so a test that leaves either
    behind changes what every later test in the process sees - and the order
    is shuffled, so that failure would land on somebody else.
    """
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(settings, "EXTRA_CAPABILITY_PACKAGES", [])
    registry_before = set(REGISTRY)
    discovered_before = set(DISCOVERED_CAPABILITY_IDS)
    loaded_before = set(_registry._extra_packages_loaded)
    modules_before = set(sys.modules)
    yield tmp_path
    for capability_id in set(REGISTRY) - registry_before:
        del REGISTRY[capability_id]
    DISCOVERED_CAPABILITY_IDS.clear()
    DISCOVERED_CAPABILITY_IDS.update(discovered_before)
    _registry._extra_packages_loaded.clear()
    _registry._extra_packages_loaded.update(loaded_before)
    for name in set(sys.modules) - modules_before:
        del sys.modules[name]


def write_package(root: Path, name: str, capability_id: str) -> None:
    package = root / name
    package.mkdir()
    (package / "__init__.py").write_text(
        REGISTERING.format(capability_id=capability_id), encoding="utf-8"
    )
    importlib.invalidate_caches()


def test_a_named_package_outside_capabilities_registers(extra_packages: Path):
    write_package(extra_packages, "acme_weather", "acme_weather")
    # Named twice on purpose: the second listing is a no-op, not a duplicate
    # registration refusing to load.
    settings.EXTRA_CAPABILITY_PACKAGES = ["acme_weather", "acme_weather"]

    load_builtins()
    load_builtins()

    assert get("acme_weather").name == "Discovered"
    assert "acme_weather" in {definition.id for definition in all_capabilities()}
    assert "acme_weather" in DISCOVERED_CAPABILITY_IDS


def test_an_empty_list_discovers_nothing(extra_packages: Path):
    before = set(REGISTRY)
    discovered_before = set(DISCOVERED_CAPABILITY_IDS)

    load_builtins()

    assert set(REGISTRY) == before
    assert discovered_before == DISCOVERED_CAPABILITY_IDS


def test_a_package_that_does_not_import_is_refused_by_name(extra_packages: Path):
    settings.EXTRA_CAPABILITY_PACKAGES = ["acme_missing"]

    with pytest.raises(RuntimeError, match=r"acme_missing.*does not import"):
        load_builtins()

    # Not marked loaded: fixing the name - or installing the package - and
    # looking again is enough, with no restart of the refusal.
    write_package(extra_packages, "acme_missing", "acme_missing")
    load_builtins()
    assert get("acme_missing").id == "acme_missing"


def test_a_package_registering_nothing_is_refused(extra_packages: Path):
    package = extra_packages / "acme_empty"
    package.mkdir()
    (package / "__init__.py").write_text('"""No registration here."""\n', encoding="utf-8")
    importlib.invalidate_caches()
    settings.EXTRA_CAPABILITY_PACKAGES = ["acme_empty"]

    with pytest.raises(RuntimeError, match=r"acme_empty.*without registering"):
        load_builtins()


def test_a_discovered_id_colliding_with_a_builtin_is_refused(extra_packages: Path):
    load_builtins()
    write_package(extra_packages, "acme_clock", "clock")
    settings.EXTRA_CAPABILITY_PACKAGES = ["acme_clock"]

    with pytest.raises(RuntimeError, match="already registered"):
        load_builtins()


def test_a_package_already_imported_is_not_refused(extra_packages: Path):
    """Its registration already ran; which ids were its cannot be told apart.

    So it loads, and it is not claimed as discovered - the documented reason
    to list a package and let the registry import it, rather than importing
    it first somewhere else.
    """
    write_package(extra_packages, "acme_early", "acme_early")
    importlib.import_module("acme_early")
    settings.EXTRA_CAPABILITY_PACKAGES = ["acme_early"]

    load_builtins()

    assert get("acme_early").id == "acme_early"
    assert "acme_early" not in DISCOVERED_CAPABILITY_IDS
