from __future__ import annotations

import logging
import os
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from pydantic import ValidationError

from arc.forge.types import OFFICIAL_REGISTRY_URL, RegistryIndex, RegistryServiceEntry

logger = logging.getLogger(__name__)

_MAX_REGISTRY_BYTES = 1_000_000
_DEFAULT_TIMEOUT = 8.0
_DEFAULT_TTL = 15 * 60
_USER_AGENT = "ARC-V2-Forge/1"


class RegistryError(RuntimeError):
    """Raised when the official ARC service registry cannot be used safely."""


class ServiceRegistryClient:
    """Fetch and cache the HTTPS-delivered official ARC service catalog.

    The registry is fetched only from the configured HTTPS endpoint. Individual
    service repository URLs are validated by the Pydantic registry models and
    restricted to the ARC-V2-AI GitHub organization.
    """

    def __init__(
        self,
        *,
        url: str = OFFICIAL_REGISTRY_URL,
        cache_path: str | Path | None = None,
        ttl_seconds: int = _DEFAULT_TTL,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "raw.githubusercontent.com":
            raise ValueError(
                "The official registry URL must use raw.githubusercontent.com over HTTPS"
            )

        self.url = url
        self.cache_path = Path(cache_path or self._default_cache_path()).expanduser()
        self.ttl_seconds = max(0, ttl_seconds)
        self.timeout = timeout
        self._memory: RegistryIndex | None = None
        self._memory_loaded_at: float | None = None

    @staticmethod
    def _default_cache_path() -> Path:
        cache_root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        return cache_root / "arc" / "registry-v1.json"

    def get(self, service_id: str, *, refresh: bool = False) -> RegistryServiceEntry:
        registry = self.load(refresh=refresh)
        entry = registry.services.get(service_id)
        if entry is None and not refresh:
            # A recently published service may not be present in a fresh cache.
            # Refresh once on a miss rather than making every successful lookup
            # bypass the cache.
            registry = self.load(refresh=True)
            entry = registry.services.get(service_id)
        if entry is not None:
            return entry

        available = ", ".join(sorted(registry.services)) or "none"
        raise RegistryError(
            f"Unknown official ARC service '{service_id}'. Available services: {available}"
        )

    def load(self, *, refresh: bool = False) -> RegistryIndex:
        if (
            self._memory is not None
            and not refresh
            and self._memory_loaded_at is not None
            and time.monotonic() - self._memory_loaded_at < self.ttl_seconds
        ):
            return self._memory

        cached = self._read_cache()
        if not refresh and cached is not None and self._cache_is_fresh():
            self._memory = cached
            self._memory_loaded_at = time.monotonic()
            return cached

        try:
            payload = self._fetch()
            registry = self._parse(payload)
            try:
                self._write_cache(payload)
            except OSError as exc:
                logger.warning("Could not cache official ARC registry: %s", exc)
            self._memory = registry
            self._memory_loaded_at = time.monotonic()
            return registry
        except (OSError, URLError, TimeoutError, RegistryError, ValidationError) as exc:
            if cached is not None:
                logger.warning(
                    "Could not refresh official ARC registry; using cached copy: %s",
                    exc,
                )
                self._memory = cached
                self._memory_loaded_at = time.monotonic()
                return cached
            raise RegistryError(f"Could not load official ARC service registry: {exc}") from exc

    def _fetch(self) -> bytes:
        request = Request(
            self.url,
            headers={
                "Accept": "application/json",
                "User-Agent": _USER_AGENT,
                "Cache-Control": "no-cache",
            },
            method="GET",
        )
        with urlopen(request, timeout=self.timeout) as response:
            final_url = urlparse(response.geturl())
            if (
                final_url.scheme != "https"
                or final_url.hostname != "raw.githubusercontent.com"
                or final_url.port not in {None, 443}
            ):
                raise RegistryError("Registry request redirected outside raw.githubusercontent.com")
            payload = response.read(_MAX_REGISTRY_BYTES + 1)

        if not payload:
            raise RegistryError("The official ARC registry returned an empty response")
        if len(payload) > _MAX_REGISTRY_BYTES:
            raise RegistryError("The official ARC registry exceeds the 1 MB size limit")
        return payload

    @staticmethod
    def _parse(payload: bytes) -> RegistryIndex:
        try:
            return RegistryIndex.model_validate_json(payload)
        except ValidationError as exc:
            raise RegistryError(f"Invalid official ARC registry data: {exc}") from exc

    def _read_cache(self) -> RegistryIndex | None:
        try:
            if not self.cache_path.is_file():
                return None
            if self.cache_path.stat().st_size > _MAX_REGISTRY_BYTES:
                logger.warning("Ignoring oversized ARC registry cache: %s", self.cache_path)
                return None
            return self._parse(self.cache_path.read_bytes())
        except (OSError, RegistryError, ValidationError) as exc:
            logger.warning("Ignoring invalid ARC registry cache: %s", exc)
            return None

    def _cache_is_fresh(self) -> bool:
        try:
            age = time.time() - self.cache_path.stat().st_mtime
        except OSError:
            return False
        return 0 <= age < self.ttl_seconds

    def _write_cache(self, payload: bytes) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{self.cache_path.name}.",
            suffix=".tmp",
            dir=self.cache_path.parent,
        )
        temporary = Path(temporary_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.cache_path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
