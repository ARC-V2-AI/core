from __future__ import annotations

import json
from urllib.error import URLError

import pytest
from pydantic import ValidationError

from arc.forge.registry import RegistryError, ServiceRegistryClient
from arc.forge.types import RegistryIndex


VALID_REGISTRY = {
    "schema_version": 1,
    "services": {
        "sample": {
            "repository": "https://github.com/ARC-V2-AI/sample.git",
            "ref": "v1.2.3",
            "metadata": {
                "module": "sample.service",
                "name": "Sample Service",
                "description": "A test service.",
                "restart": "on-failure",
                "health": "restart",
                "depends": [],
                "system_dependencies": [],
            },
        }
    },
}


def test_registry_parser_accepts_valid_catalog_and_release_ref() -> None:
    registry = ServiceRegistryClient._parse(json.dumps(VALID_REGISTRY).encode())

    assert registry.schema_version == 1
    entry = registry.services["sample"]
    assert entry.repository == "https://github.com/ARC-V2-AI/sample.git"
    assert entry.ref == "v1.2.3"
    assert entry.metadata.module == "sample.service"


def test_registry_parser_rejects_non_arc_repository() -> None:
    invalid = json.loads(json.dumps(VALID_REGISTRY))
    invalid["services"]["sample"]["repository"] = "https://github.com/other/sample.git"

    with pytest.raises(RegistryError, match="Invalid official ARC registry data"):
        ServiceRegistryClient._parse(json.dumps(invalid).encode())


def test_registry_parser_rejects_unknown_metadata_fields() -> None:
    invalid = json.loads(json.dumps(VALID_REGISTRY))
    invalid["services"]["sample"]["metadata"]["shell_command"] = "unsafe"

    with pytest.raises(RegistryError, match="Invalid official ARC registry data"):
        ServiceRegistryClient._parse(json.dumps(invalid).encode())


def test_registry_client_rejects_non_https_or_non_raw_host() -> None:
    with pytest.raises(ValueError, match="raw.githubusercontent.com over HTTPS"):
        ServiceRegistryClient(url="http://example.com/registry.json")

    with pytest.raises(ValueError, match="raw.githubusercontent.com over HTTPS"):
        ServiceRegistryClient(url="https://github.com/ARC-V2-AI/registry/registry.json")


def test_registry_load_uses_valid_cache_when_refresh_fails(tmp_path, monkeypatch) -> None:
    cache_path = tmp_path / "registry.json"
    payload = json.dumps(VALID_REGISTRY).encode()
    client = ServiceRegistryClient(cache_path=cache_path, ttl_seconds=0)
    client._write_cache(payload)

    def fail_fetch():
        raise URLError("temporary network failure")

    monkeypatch.setattr(client, "_fetch", fail_fetch)

    registry = client.load(refresh=True)

    assert registry.services["sample"].ref == "v1.2.3"
    assert registry.services["sample"].metadata.name == "Sample Service"
