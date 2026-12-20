from __future__ import annotations

import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

from arc.foundation.system_dependencies import SystemDependency

# The registry is deliberately hosted in the ARC-V2-AI organization. Registry
# entries may only point to repositories owned by that same organization.
OFFICIAL_REGISTRY_URL = (
    "https://raw.githubusercontent.com/ARC-V2-AI/registry/main/registry.json"
)
OFFICIAL_REGISTRY_REPOSITORY = "https://github.com/ARC-V2-AI/registry"

# Framework packages are managed internally and are not user-installable services.
SERVICE_RUNNER_REGISTRY: dict[str, str] = {
    "arc-v2-service-runner": "https://github.com/ARC-V2-AI/service-runner.git",
}

# Backwards-compatible name for existing internal imports.
SERVICE_REGISTRY = SERVICE_RUNNER_REGISTRY

_SERVICE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
_GIT_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")


class RegistryServiceMetadata(BaseModel):
    """The registry copy of a service's [tool.arc.service] metadata.

    The service ID is the key in ``RegistryIndex.services`` and is therefore
    intentionally not duplicated in this model. Forge verifies that the ID in
    the service repository's pyproject.toml matches that key.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    module: str
    name: str
    description: str = ""
    restart: Literal["always", "on-failure", "never"] = "never"
    health: Literal["ignore", "restart", "stop"] = "ignore"
    depends: list[str] = Field(default_factory=list)
    system_dependencies: list[SystemDependency] = Field(default_factory=list)

    @field_validator("module", "name")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("Service module and name must be non-empty")
        return value

    @field_validator("depends")
    @classmethod
    def validate_dependencies(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)):
            raise ValueError("Service dependency IDs must be unique")
        for value in values:
            if not isinstance(value, str) or not _SERVICE_ID.fullmatch(value):
                raise ValueError(f"Invalid service dependency ID: {value!r}")
        return values


class RegistryServiceEntry(BaseModel):
    """One official service repository and its declared ARC service metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    repository: str
    ref: str = "main"
    metadata: RegistryServiceMetadata

    @field_validator("repository")
    @classmethod
    def validate_repository(cls, value: str) -> str:
        parsed = urlparse(value)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Invalid official service repository port") from exc
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Official service repositories must use an HTTPS GitHub URL")

        parts = parsed.path.strip("/").split("/")
        if len(parts) != 2 or parts[0].casefold() != "arc-v2-ai":
            raise ValueError("Official service repositories must belong to ARC-V2-AI")
        if not parts[1] or parts[1] in {".", ".."}:
            raise ValueError("Invalid official service repository name")

        repository = parts[1]
        if repository.endswith(".git"):
            repository = repository[:-4]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid official service repository name")

        return f"https://github.com/ARC-V2-AI/{repository}.git"

    @field_validator("ref")
    @classmethod
    def validate_ref(cls, value: str) -> str:
        if (
            not _GIT_REF.fullmatch(value)
            or value.startswith("-")
            or ".." in value
            or "//" in value
            or "@{" in value
            or value.startswith(".")
            or value.endswith(("/", ".", ".lock"))
        ):
            raise ValueError(f"Invalid Git ref: {value!r}")
        return value


class RegistryIndex(BaseModel):
    """Versioned index published by ARC-V2-Registry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    services: dict[str, RegistryServiceEntry]

    @field_validator("services")
    @classmethod
    def validate_service_ids(
        cls,
        values: dict[str, RegistryServiceEntry],
    ) -> dict[str, RegistryServiceEntry]:
        for service_id in values:
            if not _SERVICE_ID.fullmatch(service_id):
                raise ValueError(f"Invalid service ID in registry: {service_id!r}")
        return values


class ServiceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    version: str
    package: str
    description: str = ""

    module: str

    restart: str = "never"
    health: str = "ignore"

    depends: list[str] = Field(default_factory=list)
    system_dependencies: list[SystemDependency] = Field(default_factory=list)


class ResolvedSource(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    kind: Literal["local", "git", "registry"]
    location: str
    ref: str | None = None
    path: Path | None = None
    commit: str | None = None
    registry_id: str | None = None
    registry_metadata: RegistryServiceMetadata | None = None

    @field_validator("ref")
    @classmethod
    def validate_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if (
            not _GIT_REF.fullmatch(value)
            or value.startswith("-")
            or ".." in value
            or "//" in value
            or "@{" in value
            or value.startswith(".")
            or value.endswith(("/", ".", ".lock"))
        ):
            raise ValueError(f"Invalid Git ref: {value!r}")
        return value
