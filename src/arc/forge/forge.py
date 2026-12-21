from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any, Callable

import yaml
import tomli_w

from arc.forge.lock_manager import LockFile
from arc.forge.runtime import (
    SERVICE_RUNNER_PACKAGE,
    RuntimeBootstrap,
    VirtualEnvManager,
)
from arc.forge.registry import RegistryError, ServiceRegistryClient
from arc.forge.types import ResolvedSource, ServiceSpec
from arc.foundation.constants import (
    SERVICE_CONFIG,
    SERVICE_LOCK,
    SERVICE_RUNTIME_DIR,
)
from arc.foundation.system_dependencies import SystemDependencyChecker

logger = logging.getLogger(__name__)


class ForgeError(RuntimeError):
    """Base exception for Forge errors."""


class ServiceNotFoundError(ForgeError):
    pass


class ServiceAlreadyInstalledError(ForgeError):
    pass


class InvalidServiceError(ForgeError):
    pass


class InstallationError(ForgeError):
    pass


class DependencyInstallationDeclinedError(ForgeError):
    pass


class Forge:
    def __init__(
        self,
        runtime: VirtualEnvManager,
        lock: LockFile,
        services_config: Path,
        autofix: bool = False,
    ) -> None:
        self.runtime: VirtualEnvManager = runtime
        self.lock: LockFile = lock
        self.services_config: Path = services_config
        self._autofix: bool = autofix

        self.bootstrap: RuntimeBootstrap = RuntimeBootstrap(runtime)
        self.system_dependencies = SystemDependencyChecker(runtime.python)
        self.registry = ServiceRegistryClient()

    def list(self) -> list[ServiceSpec]:
        data = self.lock.load()
        services: list[ServiceSpec] = []

        for package in data.get("package", []):
            if not isinstance(package, dict):
                continue

            service = package.get("service")
            if not isinstance(service, dict):
                continue

            try:
                services.append(
                    ServiceSpec(
                        id=service["id"],
                        name=service.get("name", package["name"]),
                        version=package["version"],
                        package=package["name"],
                        description=service.get("description", ""),
                        module=service["module"],
                        restart=service.get("restart", "never"),
                        health=service.get("health", "ignore"),
                        depends=service.get("depends", []),
                        system_dependencies=service.get("system_dependencies", []),
                    )
                )
            except (KeyError, TypeError) as exc:
                logger.warning(
                    "Ignoring invalid service lock entry: %r (%s)",
                    package,
                    exc,
                )

        return sorted(services, key=lambda spec: spec.id)

    def list_native(self) -> list[tuple[str, str, ServiceSpec | None]]:
        """List official ARC services and their installed state.

        A service is considered installed when Forge has a corresponding
        service record in the ARC lock file. This distinguishes managed ARC
        services from unrelated distributions that happen to be present in
        the shared Python environment.
        """
        installed = {spec.id: spec for spec in self.list()}
        try:
            services = self.registry.load().services
        except RegistryError as exc:
            raise ForgeError(str(exc)) from exc

        return [
            (service_id, entry.repository, installed.get(service_id))
            for service_id, entry in sorted(services.items())
        ]

    @classmethod
    def from_env(cls, autofix: bool = False) -> Forge:
        runtime = VirtualEnvManager(SERVICE_RUNTIME_DIR)
        lock = LockFile(SERVICE_LOCK)
        return cls(runtime, lock, SERVICE_CONFIG, autofix)

    @staticmethod
    def _resolve_source(source: str | Path) -> ResolvedSource:
        value = str(source).strip()
        path = Path(value).expanduser()

        if path.exists():
            if not path.is_dir():
                raise ForgeError(f"Local source exists but is not a directory: {path}")
            return ResolvedSource(
                kind="local",
                location=str(path.resolve()),
                path=path.resolve(),
            )

        # Accept uv-style VCS prefixes as well as ordinary Git URLs.
        git_value = value[4:] if value.startswith("git+") else value
        if git_value.startswith(("https://", "http://", "ssh://", "git@")):
            return ResolvedSource(kind="git", location=git_value)

        if not value:
            raise ForgeError("A package name, Git URL, or local project path is required.")

        return ResolvedSource(kind="registry", location=value)

    @staticmethod
    def _checkout_git(url: str, *, ref: str | None = None) -> tuple[Path, str]:
        if shutil.which("git") is None:
            raise ForgeError("Git is required to install Git sources but was not found.")

        temporary = Path(tempfile.mkdtemp(prefix="arc-forge-"))
        command = ["git", "clone", "--depth", "1"]
        if ref:
            command.extend(["--branch", ref])
        command.extend(["--", url, str(temporary)])

        try:
            subprocess.run(
                command,
                check=True,
                text=True,
                capture_output=True,
                timeout=300,
            )
            result = subprocess.run(
                ["git", "-C", str(temporary), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
                timeout=10,
            )
            commit = result.stdout.strip()
            if len(commit) != 40 or any(char not in "0123456789abcdef" for char in commit.lower()):
                raise ForgeError(f"Git returned an invalid commit for repository: {url}")
            return temporary, commit
        except subprocess.TimeoutExpired as exc:
            shutil.rmtree(temporary, ignore_errors=True)
            raise ForgeError(f"Timed out resolving Git repository: {url}") from exc
        except subprocess.CalledProcessError as exc:
            shutil.rmtree(temporary, ignore_errors=True)
            details = (exc.stderr or exc.stdout or "").strip()
            raise ForgeError(
                f"Failed to clone repository: {url}"
                + (f"\n{details}" if details else "")
            ) from exc
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

    def _resolve_project(self, source: ResolvedSource) -> ResolvedSource:
        if source.kind == "local":
            if source.path is None:
                raise ForgeError("Local source has no project path.")
            return source

        if source.kind == "registry":
            try:
                entry = self.registry.get(source.location)
            except RegistryError as exc:
                raise ServiceNotFoundError(str(exc)) from exc
            source = source.model_copy(
                update={
                    "kind": "git",
                    "location": entry.repository,
                    "ref": entry.ref,
                    "registry_id": source.location,
                    "registry_metadata": entry.metadata,
                }
            )

        if source.kind == "git":
            path, commit = self._checkout_git(source.location, ref=source.ref)
            return source.model_copy(update={"path": path, "commit": commit})

        raise ForgeError(f"Unsupported source type: {source.kind}")

    @staticmethod
    def _read_service_spec(project_dir: Path) -> ServiceSpec:
        pyproject = project_dir / "pyproject.toml"
        if not pyproject.is_file():
            raise ForgeError(f"Missing pyproject.toml: {pyproject}")

        try:
            with pyproject.open("rb") as file:
                data = tomllib.load(file)
        except tomllib.TOMLDecodeError as exc:
            raise ForgeError(f"Invalid pyproject.toml: {pyproject}") from exc
        except OSError as exc:
            raise ForgeError(f"Could not read {pyproject}: {exc}") from exc

        project = data.get("project")
        if not isinstance(project, dict):
            raise ForgeError(f"Missing [project] section in {pyproject}")

        tool = data.get("tool", {})
        arc = tool.get("arc", {}).get("service") if isinstance(tool, dict) else None
        if not isinstance(arc, dict):
            raise ForgeError(f"Missing [tool.arc.service] in {pyproject}")

        try:
            return ServiceSpec(
                id=arc["id"],
                name=arc.get("name", project["name"]),
                version=project["version"],
                package=project["name"],
                description=arc.get("description", project.get("description", "")),
                module=arc["module"],
                restart=arc.get("restart", "never"),
                health=arc.get("health", "ignore"),
                depends=arc.get("depends", []),
                system_dependencies=arc.get("system_dependencies", []),
            )
        except KeyError as exc:
            raise ForgeError(
                f"Missing required service metadata field: {exc.args[0]}"
            ) from exc

    def _resolve_spec(
        self,
        source: ResolvedSource,
    ) -> tuple[ResolvedSource, ServiceSpec]:
        resolved = self._resolve_project(source)
        try:
            if resolved.path is None:
                raise ForgeError("Source could not be resolved to a project directory.")

            spec = self._read_service_spec(resolved.path)
            self._validate_spec(spec)
            if resolved.registry_id is not None:
                self._validate_registry_metadata(resolved.registry_id, spec, resolved)
            return resolved, spec
        except Exception:
            # A metadata or validation error must not leave a temporary clone behind.
            if resolved.kind == "git" and resolved.path is not None:
                shutil.rmtree(resolved.path, ignore_errors=True)
            raise

    @staticmethod
    def _validate_spec(spec: ServiceSpec) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", spec.id):
            raise ForgeError(f"Invalid service ID: {spec.id!r}")
        if spec.id in spec.depends:
            raise ForgeError(f"Service '{spec.id}' cannot depend on itself.")
        if spec.restart not in {"always", "on-failure", "never"}:
            raise ForgeError(f"Invalid restart policy for '{spec.id}': {spec.restart}")
        if spec.health not in {"ignore", "restart", "stop"}:
            raise ForgeError(f"Invalid health policy for '{spec.id}': {spec.health}")

        if len(set(spec.depends)) != len(spec.depends):
            raise ForgeError(f"Service '{spec.id}' contains duplicate dependencies.")
        for dependency in spec.depends:
            if not isinstance(dependency, str) or not dependency.strip():
                raise ForgeError(f"Service '{spec.id}' contains an empty dependency ID.")
            if dependency != dependency.strip():
                raise ForgeError(
                    f"Service '{spec.id}' contains an invalid dependency ID: {dependency!r}"
                )

    @staticmethod
    def _validate_registry_metadata(
        registry_id: str,
        spec: ServiceSpec,
        source: ResolvedSource,
    ) -> None:
        if spec.id != registry_id:
            raise InvalidServiceError(
                f"Registry entry '{registry_id}' points to a repository declaring "
                f"service ID '{spec.id}'. Refusing to install a mismatched service."
            )

        metadata = source.registry_metadata
        if metadata is None:
            raise InvalidServiceError(f"Registry metadata is missing for '{registry_id}'.")

        declared = {
            "module": spec.module,
            "name": spec.name,
            "description": spec.description,
            "restart": spec.restart,
            "health": spec.health,
            "depends": spec.depends,
            "system_dependencies": [
                item.model_dump() for item in spec.system_dependencies
            ],
        }
        registered = metadata.model_dump()
        if declared != registered:
            differing = sorted(
                key for key in set(declared) | set(registered)
                if declared.get(key) != registered.get(key)
            )
            raise InvalidServiceError(
                f"Registry metadata for '{registry_id}' does not match the repository's "
                f"[tool.arc.service] declaration (fields: {', '.join(differing)}). "
                "Update the registry or the service repository so they agree."
            )

    @staticmethod
    def _source_from_lock(record: dict[str, Any]) -> ResolvedSource:
        source = record.get("source")
        if not isinstance(source, dict):
            raise ForgeError(f"Package '{record.get('name', '<unknown>')}' has no source record.")

        source_type = source.get("type")
        if source_type == "path":
            location = source.get("path")
        elif source_type == "git":
            location = source.get("url")
        elif source_type == "registry":
            location = source.get("name") or source.get("location") or source.get("url")
        else:
            raise ForgeError(
                f"Unsupported source type '{source_type}' in lock entry "
                f"'{record.get('name', '<unknown>')}'."
            )

        if not isinstance(location, str) or not location:
            raise ForgeError(
                f"Invalid source location in lock entry '{record.get('name', '<unknown>')}'."
            )

        if source_type == "git":
            registry_id = source.get("registry_id")
            if isinstance(registry_id, str) and registry_id:
                return ResolvedSource(kind="registry", location=registry_id)

            ref = source.get("ref") if isinstance(source.get("ref"), str) else None
            commit = source.get("commit") if isinstance(source.get("commit"), str) else None
            return ResolvedSource(
                kind="git",
                location=location,
                ref=ref,
                commit=commit,
            )

        return Forge._resolve_source(location)

    def _load_services_config(self) -> dict[str, Any]:
        if not self.services_config.exists():
            logger.warning(
                "Expected 'services.arc.yaml' file at: %s, but it does not exist",
                self.services_config,
            )
            return {"services": {}}

        try:
            with self.services_config.open("r", encoding="utf-8") as file:
                data = yaml.safe_load(file)
        except yaml.YAMLError as exc:
            raise ForgeError(
                f"Invalid services configuration: {self.services_config}"
            ) from exc
        except OSError as exc:
            raise ForgeError(f"Could not read services configuration: {exc}") from exc

        if data is None:
            return {"services": {}}
        if not isinstance(data, dict):
            raise ForgeError("services.arc.yaml must contain a mapping.")
        if data.get("services") is None:
            data["services"] = {}
        if not isinstance(data["services"], dict):
            raise ForgeError("'services' must be a mapping.")

        return data

    def _write_services_config(self, data: dict[str, Any]) -> None:
        self.services_config.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.services_config.with_suffix(".yaml.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                yaml.safe_dump(data, file, sort_keys=False)
            temporary.replace(self.services_config)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise ForgeError(f"Could not write service configuration: {exc}") from exc

    @staticmethod
    def _service_config_entry(spec: ServiceSpec) -> dict[str, Any]:
        return {
            "package": spec.package,
            "version": spec.version,
            "module": spec.module,
            "restart": spec.restart,
            "health": spec.health,
            "depends": spec.depends,
            "system_dependencies": [
                dependency.model_dump() for dependency in spec.system_dependencies
            ],
        }

    def _register_service(self, spec: ServiceSpec) -> None:
        data = self._load_services_config()
        services = data["services"]
        existing = services.get(spec.id)

        if existing is not None:
            if self._autofix:
                logger.warning(
                    "Replacing existing service config entry for %s (%s) due to autofix.",
                    spec.name,
                    spec.id,
                )
            else:
                raise ServiceAlreadyInstalledError(
                    f"Service '{spec.id}' is already registered. To override run with --autofix"
                )

        services[spec.id] = self._service_config_entry(spec)
        self._write_services_config(data)

    def _sync_services_config(self, specs: list[ServiceSpec]) -> None:
        """Refresh the service metadata for all upgraded services in one write."""
        data = self._load_services_config()
        services = data["services"]
        for spec in specs:
            services[spec.id] = self._service_config_entry(spec)
        self._write_services_config(data)

    def _remove_service_config(self, service_id: str) -> None:
        data = self._load_services_config()
        services = data["services"]
        if service_id not in services:
            return

        del services[service_id]
        self._write_services_config(data)

    @staticmethod
    def _lock_record(
        spec: ServiceSpec,
        source: ResolvedSource,
    ) -> dict[str, Any]:
        if source.kind == "local":
            source_data = {
                "type": "path",
                "path": source.location,
            }
        elif source.kind == "git":
            source_data = {
                "type": "git",
                "url": source.location,
            }
            if source.registry_id:
                source_data["registry_id"] = source.registry_id
            if source.ref:
                source_data["ref"] = source.ref
            if source.commit:
                source_data["commit"] = source.commit
        else:
            raise ForgeError(f"Cannot lock unresolved source type: {source.kind}")

        return {
            "name": spec.package,
            "version": spec.version,
            "source": source_data,
            "service": {
                "id": spec.id,
                "name": spec.name,
                "description": spec.description,
                "module": spec.module,
                "restart": spec.restart,
                "health": spec.health,
                "depends": spec.depends,
                "system_dependencies": [
                    dependency.model_dump()
                    for dependency in spec.system_dependencies
                ],
            },
        }

    def _find_locked_service(self, service_id: str) -> dict[str, Any] | None:
        data = self.lock.load()
        for package in data.get("package", []):
            if not isinstance(package, dict):
                continue
            service = package.get("service")
            if isinstance(service, dict) and service.get("id") == service_id:
                return package
        return None

    @staticmethod
    def _merge_uv_source(
        sources: dict[str, Any],
        package_name: str,
        source: Any,
    ) -> None:
        existing = sources.get(package_name)
        if existing is None or existing == source:
            sources[package_name] = source
            return

        # uv permits platform-specific source lists. Merge identical-compatible
        # entries while refusing ambiguous mappings for the same dependency.
        if isinstance(existing, list) and isinstance(source, list):
            merged = list(existing)
            for item in source:
                if item not in merged:
                    merged.append(item)
            sources[package_name] = merged
            return

        raise ForgeError(
            f"Conflicting uv source definitions for dependency '{package_name}'. "
            "Align the ARC component pyproject.toml files before updating."
        )

    @staticmethod
    def _build_update_project(
        projects: list[tuple[ResolvedSource, ServiceSpec]],
        project_dir: Path,
        runner_requirement: str,
    ) -> Path:
        """Create a temporary uv project representing the complete service set."""
        dependencies: list[str] = []
        sources: dict[str, Any] = {}
        indexes: dict[str, dict[str, Any]] = {}

        for resolved, spec in projects:
            if resolved.path is None:
                raise ForgeError(f"Missing checkout path for service '{spec.id}'.")

            pyproject = resolved.path / "pyproject.toml"
            try:
                with pyproject.open("rb") as file:
                    data = tomllib.load(file)
            except OSError as exc:
                raise ForgeError(f"Could not read {pyproject}: {exc}") from exc
            except tomllib.TOMLDecodeError as exc:
                raise ForgeError(f"Invalid pyproject.toml: {pyproject}") from exc

            tool = data.get("tool", {})
            uv_config = tool.get("uv", {}) if isinstance(tool, dict) else {}
            if not isinstance(uv_config, dict):
                raise ForgeError(f"Invalid [tool.uv] configuration in {pyproject}")

            project_sources = uv_config.get("sources", {})
            if not isinstance(project_sources, dict):
                raise ForgeError(f"Invalid [tool.uv.sources] table in {pyproject}")

            for dependency, source in project_sources.items():
                if dependency == spec.package:
                    continue
                Forge._merge_uv_source(sources, dependency, source)

            project_indexes = uv_config.get("index", [])
            if isinstance(project_indexes, dict):
                project_indexes = [project_indexes]
            if not isinstance(project_indexes, list):
                raise ForgeError(f"Invalid [[tool.uv.index]] entries in {pyproject}")

            for index in project_indexes:
                if not isinstance(index, dict) or not isinstance(index.get("name"), str):
                    raise ForgeError(f"Invalid named uv index in {pyproject}")
                index_name = index["name"]
                existing_index = indexes.get(index_name)
                if existing_index is not None and existing_index != index:
                    raise ForgeError(
                        f"Conflicting definitions for uv index '{index_name}' "
                        "across ARC services."
                    )
                indexes[index_name] = index

            dependencies.append(f"{spec.package}=={spec.version}")
            Forge._merge_uv_source(
                sources,
                spec.package,
                {"path": str(resolved.path.resolve())},
            )

        # ARC Core and its service runner share a release/API contract. Pin the
        # runner to the version provided by this Core installation, overriding
        # an unpinned branch source declared by an individual service.
        if not runner_requirement.startswith("git+") or "@" not in runner_requirement:
            raise ForgeError("Invalid ARC service-runner source requirement.")
        runner_url, runner_ref = runner_requirement[4:].rsplit("@", 1)
        if not runner_ref.startswith("v"):
            raise ForgeError("ARC service-runner source must use a version tag.")
        runner_version = runner_ref[1:]
        dependencies.append(f"{SERVICE_RUNNER_PACKAGE}=={runner_version}")
        sources[SERVICE_RUNNER_PACKAGE] = {
            "git": runner_url,
            "tag": runner_ref,
        }

        manifest: dict[str, Any] = {
            "project": {
                "name": "arc-forge-update-set",
                "version": "0.0.0",
                "requires-python": ">=3.11",
                "dependencies": dependencies,
            },
            "tool": {
                "uv": {
                    "package": False,
                    "sources": sources,
                }
            },
        }
        if indexes:
            manifest["tool"]["uv"]["index"] = list(indexes.values())

        project_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = project_dir / "pyproject.toml"
        try:
            manifest_path.write_text(tomli_w.dumps(manifest), encoding="utf-8")
        except OSError as exc:
            raise ForgeError(f"Could not write temporary update manifest: {exc}") from exc

        return manifest_path

    def _resolve_dependency_plan(
        self,
        root_source: ResolvedSource,
        root_spec: ServiceSpec,
    ) -> tuple[
        list[tuple[ResolvedSource, ServiceSpec]],
        list[ServiceSpec],
        list[ResolvedSource],
    ]:
        """Resolve the full dependency graph in dependency-first order.

        Already-installed services are traversed using their lock-file metadata
        but are not cloned or reinstalled. Missing services are resolved by ID
        through the official registry and validated against their repository's
        [tool.arc.service] declaration before they enter the plan.
        """
        installed = {spec.id: spec for spec in self.list()}
        if root_spec.id in installed:
            raise ServiceAlreadyInstalledError(
                f"Service '{root_spec.id}' is already installed. Use 'arc update' to update it."
            )

        resolved_sources: list[ResolvedSource] = []
        install_projects: list[tuple[ResolvedSource, ServiceSpec]] = []
        graph_specs: list[ServiceSpec] = []
        visited: set[str] = set()
        visiting: list[str] = []
        loaded: dict[str, tuple[ResolvedSource | None, ServiceSpec]] = {
            root_spec.id: (root_source, root_spec)
        }

        def resolve_service(service_id: str) -> tuple[ResolvedSource | None, ServiceSpec]:
            cached = loaded.get(service_id)
            if cached is not None:
                return cached

            installed_spec = installed.get(service_id)
            if installed_spec is not None:
                actual_version = self.runtime.installed_version(installed_spec.package)
                if actual_version != installed_spec.version:
                    raise ForgeError(
                        f"Service '{service_id}' is recorded as version "
                        f"'{installed_spec.version}' but the ARC runtime contains "
                        f"'{actual_version or 'no package'}'. Run 'arc update' to repair it."
                    )
                loaded[service_id] = (None, installed_spec)
                return None, installed_spec

            dependency_source = self._resolve_source(service_id)
            if dependency_source.kind != "registry":
                raise ForgeError(
                    f"Dependency '{service_id}' must resolve through the official ARC registry."
                )
            resolved, dependency_spec = self._resolve_spec(dependency_source)
            resolved_sources.append(resolved)

            if dependency_spec.id != service_id:
                raise InvalidServiceError(
                    f"Dependency ID mismatch: requested '{service_id}', "
                    f"repository declares '{dependency_spec.id}'."
                )

            loaded[service_id] = (resolved, dependency_spec)
            return resolved, dependency_spec

        def visit(service_id: str) -> None:
            if service_id in visited:
                return
            if service_id in visiting:
                cycle_start = visiting.index(service_id)
                cycle = visiting[cycle_start:] + [service_id]
                raise ForgeError(
                    "ARC service dependency cycle detected: " + " -> ".join(cycle)
                )

            resolved, spec = resolve_service(service_id)
            self._validate_spec(spec)
            visiting.append(service_id)
            for dependency_id in spec.depends:
                visit(dependency_id)
            visiting.pop()
            visited.add(service_id)

            graph_specs.append(spec)
            if resolved is not None:
                install_projects.append((resolved, spec))

        try:
            visit(root_spec.id)

            planned_packages: dict[str, str] = {}
            installed_packages = {
                spec.package: spec.id for spec in installed.values()
            }
            for _, spec in install_projects:
                previous_id = (
                    planned_packages.get(spec.package)
                    or installed_packages.get(spec.package)
                )
                if previous_id is not None and previous_id != spec.id:
                    raise InvalidServiceError(
                        f"Package '{spec.package}' is declared by multiple ARC services "
                        f"('{previous_id}' and '{spec.id}')."
                    )
                planned_packages[spec.package] = spec.id

            return install_projects, graph_specs, resolved_sources
        except BaseException:
            for resolved in resolved_sources:
                if resolved.kind == "git" and resolved.path is not None:
                    shutil.rmtree(resolved.path, ignore_errors=True)
            raise

    def install(
        self,
        source: str | Path,
        *,
        confirm_dependencies: Callable[[list[ServiceSpec]], bool] | None = None,
    ) -> ServiceSpec:
        """Install a service and all missing ARC service dependencies.

        The caller supplies the confirmation callback so interactive prompting
        remains in the CLI layer. Non-interactive callers must explicitly
        approve dependency installation when the graph contains missing nodes.
        """
        self.bootstrap.ensure(self._autofix)
        resolved_source = self._resolve_source(source)
        resolved_source, root_spec = self._resolve_spec(resolved_source)
        aggregate_dir = Path(tempfile.mkdtemp(prefix="arc-forge-install-set-"))
        resolved_sources: list[ResolvedSource] = [resolved_source]

        try:
            install_projects, graph_specs, dependency_sources = self._resolve_dependency_plan(
                resolved_source,
                root_spec,
            )
            resolved_sources.extend(dependency_sources)

            root_id = root_spec.id
            planned_ids = {spec.id for _, spec in install_projects}
            missing_dependencies = [
                spec for spec in graph_specs
                if spec.id != root_id and spec.id in planned_ids
            ]
            if missing_dependencies:
                if confirm_dependencies is None:
                    dependency_ids = ", ".join(spec.id for spec in missing_dependencies)
                    raise ForgeError(
                        "Missing ARC service dependencies must be approved before installation: "
                        f"{dependency_ids}. Supply confirm_dependencies to approve them."
                    )
                if not confirm_dependencies(missing_dependencies):
                    raise DependencyInstallationDeclinedError(
                        "Installation cancelled because required ARC service dependencies "
                        "were declined."
                    )

            if not install_projects:
                raise InstallationError("The resolved installation plan is empty.")

            # Detect stale config/lock entries before changing the shared runtime.
            new_specs = [spec for _, spec in install_projects]
            lock_data = self.lock.load()
            package_records = lock_data.get("package", [])
            if not isinstance(package_records, list):
                raise ForgeError("The ARC lock file contains an invalid package list.")
            existing_names = {
                record.get("name")
                for record in package_records
                if isinstance(record, dict)
            }
            for spec in new_specs:
                if spec.package in existing_names:
                    raise InvalidServiceError(
                        f"Package '{spec.package}' already exists in the ARC lock file."
                    )

            configured_services = self._load_services_config()["services"]
            for spec in new_specs:
                if spec.id in configured_services and not self._autofix:
                    raise ServiceAlreadyInstalledError(
                        f"Service '{spec.id}' is already present in services.arc.yaml. "
                        "Use --autofix to replace the stale configuration entry."
                    )

            # All new services are solved together, so uv sees their complete
            # dependency set and every project's tool.uv.sources/index settings.
            self._build_update_project(
                install_projects,
                aggregate_dir,
                self.bootstrap.runner_requirement(),
            )
            self.runtime.sync_project(aggregate_dir)

            for _, spec in install_projects:
                installed_version = self.runtime.installed_version(spec.package)
                if installed_version != spec.version:
                    raise InstallationError(
                        f"Installed package '{spec.package}' reports version "
                        f"'{installed_version or 'not installed'}', expected '{spec.version}'."
                    )

            # Check declared dependencies and ELF DT_NEEDED entries for every
            # service in the resolved tree, including services already present.
            for spec in graph_specs:
                report = self.system_dependencies.check(
                    package=spec.package,
                    module=spec.module,
                    declared=spec.system_dependencies,
                )
                if report.has_findings:
                    logger.warning(
                        "%s",
                        report.format(
                            service_name=spec.id,
                            stage="install",
                            color="yellow",
                        ),
                    )

            self._sync_services_config(new_specs)

            records_to_add = [
                self._lock_record(spec, resolved)
                for resolved, spec in install_projects
            ]
            self.lock.replace_packages([*package_records, *records_to_add])

            return root_spec

        finally:
            shutil.rmtree(aggregate_dir, ignore_errors=True)
            for resolved in resolved_sources:
                if resolved.kind == "git" and resolved.path is not None:
                    shutil.rmtree(resolved.path, ignore_errors=True)

    @staticmethod
    def _validate_dependency_graph(specs: list[ServiceSpec]) -> None:
        """Validate service IDs, dependency references, and cycles for a full graph."""
        by_id: dict[str, ServiceSpec] = {}
        package_owners: dict[str, str] = {}
        for spec in specs:
            existing = by_id.get(spec.id)
            if existing is not None and existing.package != spec.package:
                raise InvalidServiceError(
                    f"ARC service ID '{spec.id}' is declared by multiple packages."
                )
            by_id[spec.id] = spec

            owner = package_owners.get(spec.package)
            if owner is not None and owner != spec.id:
                raise InvalidServiceError(
                    f"Package '{spec.package}' is declared by services '{owner}' and '{spec.id}'."
                )
            package_owners[spec.package] = spec.id

        missing_edges = [
            (spec.id, dependency_id)
            for spec in specs
            for dependency_id in spec.depends
            if dependency_id not in by_id
        ]
        if missing_edges:
            missing = ", ".join(
                f"'{service_id}' -> '{dependency_id}'"
                for service_id, dependency_id in missing_edges
            )
            raise ForgeError(
                "The ARC service dependency graph contains unresolved IDs: "
                f"{missing}. Install the missing services before starting ARC."
            )

        visited: set[str] = set()
        visiting: list[str] = []

        def visit(service_id: str) -> None:
            if service_id in visited:
                return
            if service_id in visiting:
                cycle_start = visiting.index(service_id)
                cycle = visiting[cycle_start:] + [service_id]
                raise ForgeError(
                    "ARC service dependency cycle detected: " + " -> ".join(cycle)
                )

            visiting.append(service_id)
            for dependency_id in by_id[service_id].depends:
                visit(dependency_id)
            visiting.pop()
            visited.add(service_id)

        for service_id in by_id:
            visit(service_id)

    def update(
        self,
        *,
        confirm_dependencies: Callable[[list[ServiceSpec]], bool] | None = None,
    ) -> list[tuple[str, str, str]]:
        """Update every locked ARC service as one dependency-resolution operation.

        Each source is inspected first so the new service metadata and package
        identity can be validated before changing the runtime environment. All
        project directories are then passed to uv together, allowing uv to
        resolve the complete declared dependency graph in one operation.
        """
        lock_data = self.lock.load()
        package_records = lock_data.get("package", [])
        if not package_records:
            return []
        if not isinstance(package_records, list):
            raise ForgeError("The ARC lock file contains an invalid package list.")

        self.bootstrap.ensure(self._autofix)

        resolved_sources: list[ResolvedSource] = []
        projects: list[tuple[ResolvedSource, ServiceSpec]] = []
        specs: list[ServiceSpec] = []
        updated_by_name: dict[str, dict[str, Any]] = {}
        summary: list[tuple[str, str, str]] = []
        aggregate_dir = Path(tempfile.mkdtemp(prefix="arc-forge-update-set-"))

        try:
            for record in package_records:
                if not isinstance(record, dict):
                    raise ForgeError("The ARC lock file contains an invalid package entry.")

                service_record = record.get("service")
                if not isinstance(service_record, dict):
                    raise ForgeError(
                        f"Cannot update '{record.get('name', '<unknown>')}' because "
                        "its lock entry does not contain ARC service metadata."
                    )

                package_name = record.get("name")
                if not isinstance(package_name, str) or not package_name:
                    raise ForgeError("An ARC lock entry is missing its package name.")

                source = self._source_from_lock(record)
                resolved, spec = self._resolve_spec(source)
                resolved_sources.append(resolved)

                if spec.package != package_name:
                    raise ForgeError(
                        f"The source for '{package_name}' now declares package "
                        f"'{spec.package}'. Refusing an unsafe in-place update."
                    )

                previous_service_id = service_record.get("id")
                if previous_service_id != spec.id:
                    raise ForgeError(
                        f"Service ID changed from '{previous_service_id}' to '{spec.id}' "
                        f"for package '{package_name}'. This requires an explicit migration."
                    )

                if package_name in updated_by_name:
                    raise ForgeError(f"Duplicate package in ARC lock file: {package_name}")

                projects.append((resolved, spec))
                specs.append(spec)
                updated_by_name[package_name] = self._lock_record(spec, resolved)
                summary.append((spec.id, str(record.get("version", "unknown")), spec.version))

            # A release may introduce new ARC-level dependencies. Resolve those
            # IDs from the registry before changing the runtime, just as install
            # does, then add all newly required services to this one uv operation.
            known_ids = {spec.id for spec in specs}
            required_ids = sorted({
                dependency_id
                for spec in specs
                for dependency_id in spec.depends
                if dependency_id not in known_ids
            })
            additional_projects: list[tuple[ResolvedSource, ServiceSpec]] = []
            additional_specs: list[ServiceSpec] = []
            planned_ids = set(known_ids)

            for dependency_id in required_ids:
                if dependency_id in planned_ids:
                    continue

                dependency_source = self._resolve_source(dependency_id)
                resolved_dependency, dependency_spec = self._resolve_spec(dependency_source)
                resolved_sources.append(resolved_dependency)

                dependency_projects, _dependency_graph, transitive_sources = (
                    self._resolve_dependency_plan(
                        resolved_dependency,
                        dependency_spec,
                    )
                )
                resolved_sources.extend(transitive_sources)

                for resolved, new_spec in dependency_projects:
                    if new_spec.id in planned_ids:
                        continue
                    additional_projects.append((resolved, new_spec))
                    additional_specs.append(new_spec)
                    planned_ids.add(new_spec.id)
                    updated_by_name[new_spec.package] = self._lock_record(new_spec, resolved)
                    summary.append((new_spec.id, "not installed", new_spec.version))

            if additional_specs:
                if confirm_dependencies is None:
                    dependency_ids = ", ".join(spec.id for spec in additional_specs)
                    raise ForgeError(
                        "The update requires new ARC service dependencies that need approval: "
                        f"{dependency_ids}. Supply confirm_dependencies to approve them."
                    )
                if not confirm_dependencies(additional_specs):
                    raise DependencyInstallationDeclinedError(
                        "Update cancelled because new ARC service dependencies were declined."
                    )
                projects.extend(additional_projects)
                specs.extend(additional_specs)

            self._validate_dependency_graph(specs)

            # Keep the service runner aligned with the API version bundled with
            # the currently installed ARC Core while the service graph is solved.
            self._build_update_project(
                projects,
                aggregate_dir,
                self.bootstrap.runner_requirement(),
            )
            self.runtime.sync_project(aggregate_dir, upgrade=True)

            runner_version = self.bootstrap.runner_requirement().rsplit("@v", 1)[-1]
            installed_runner_version = self.runtime.installed_version(SERVICE_RUNNER_PACKAGE)
            if installed_runner_version != runner_version:
                raise ForgeError(
                    "The ARC service-runner version does not match this Core release: "
                    f"expected '{runner_version}', "
                    f"got '{installed_runner_version or 'not installed'}'."
                )

            for spec in specs:
                installed_version = self.runtime.installed_version(spec.package)
                if installed_version != spec.version:
                    raise ForgeError(
                        f"Updated package '{spec.package}' reports version "
                        f"'{installed_version or 'not installed'}', expected '{spec.version}'."
                    )

                report = self.system_dependencies.check(
                    package=spec.package,
                    module=spec.module,
                    declared=spec.system_dependencies,
                )
                if report.has_findings:
                    logger.warning(
                        "%s",
                        report.format(service_name=spec.id, stage="install", color="yellow"),
                    )

            # Persist service metadata and lock state only after uv succeeds and
            # every updated distribution reports the version from its source.
            self._sync_services_config(specs)
            new_records = [
                updated_by_name.get(record.get("name"), record)
                for record in package_records
            ]
            new_records.extend(
                updated_by_name[spec.package] for spec in additional_specs
            )
            self.lock.replace_packages(new_records)

            return summary

        finally:
            shutil.rmtree(aggregate_dir, ignore_errors=True)
            for source in resolved_sources:
                if source.kind == "git" and source.path is not None:
                    shutil.rmtree(source.path, ignore_errors=True)

    def remove(self, service_id: str) -> None:
        record = self._find_locked_service(service_id)
        if record is None:
            raise ServiceNotFoundError(f"Unknown ARC service: {service_id}")

        package_name = record.get("name")
        if not package_name:
            raise ForgeError(f"Invalid lock record for service '{service_id}'.")

        self.runtime.remove(package_name)
        self._remove_service_config(service_id)
        self.lock.remove(package_name)

    def info(self, service_id: str) -> ServiceSpec:
        for spec in self.list():
            if spec.id == service_id:
                return spec
        raise ServiceNotFoundError(f"Service '{service_id}' is not installed.")
    