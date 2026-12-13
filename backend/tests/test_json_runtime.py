"""Third-party orjson imports must use the patched runtime without the old wheel."""

import json
import tomllib
from importlib import metadata
from pathlib import Path

import meteorjson
import numpy as np
import orjson
import pytest

pytestmark = pytest.mark.security


def test_compatibility_import_uses_the_patched_implementation() -> None:
    assert orjson.dumps is meteorjson.dumps
    assert orjson.loads is meteorjson.loads
    assert orjson.JSONDecodeError is meteorjson.JSONDecodeError
    assert orjson.JSONEncodeError is meteorjson.JSONEncodeError
    with pytest.raises(metadata.PackageNotFoundError):
        metadata.distribution("orjson")


def test_resolved_dependencies_do_not_reintroduce_upstream_orjson() -> None:
    lock = Path(__file__).parents[1] / "uv.lock"
    packages = {package["name"] for package in tomllib.loads(lock.read_text())["package"]}
    assert "orjson" not in packages
    assert {"meteorjson", "meteorjson-orjson"} <= packages


@pytest.mark.parametrize(
    "value",
    [
        {"message": "Hello, 世界", "rows": [1, None, True], "ratio": 1.25},
        {"status": "ready", "metadata": {"labels": ["mail", "knowledge"]}},
        ["one", 2, False, None],
    ],
)
def test_ordinary_json_round_trips_through_the_compatibility_import(value: object) -> None:
    encoded = orjson.dumps(value)
    assert isinstance(encoded, bytes)
    assert json.loads(encoded) == value
    assert orjson.loads(encoded) == value


def test_numpy_serialization_remains_available_to_optional_integrations() -> None:
    encoded = orjson.dumps(
        {"embedding": np.array([1.25, 2.5], dtype=np.float64)},
        option=orjson.OPT_SERIALIZE_NUMPY,
    )
    assert json.loads(encoded) == {"embedding": [1.25, 2.5]}


def test_json_error_types_remain_compatible() -> None:
    with pytest.raises(orjson.JSONDecodeError):
        orjson.loads("{")
    with pytest.raises(orjson.JSONEncodeError):
        orjson.dumps(object())
