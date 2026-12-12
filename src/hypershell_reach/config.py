from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

_TARGET_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_SOURCE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_CAPABILITY = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connect_timeout_seconds: int = Field(default=10, ge=1, le=60)
    max_timeout_seconds: int = Field(default=300, ge=1, le=900)
    max_synchronous_timeout_seconds: int | None = Field(default=None, ge=1, le=900)
    max_output_bytes: int = Field(default=262_144, ge=1_024, le=1_048_576)


class Workspace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tmp: str
    runs: str
    tasks: str
    trash: str
    candidates: str | None = None
    database: str | None = None

    @field_validator("tmp", "runs", "tasks", "trash", "candidates", "database")
    @classmethod
    def require_absolute_paths(cls, value: str | None) -> str | None:
        if value is not None and not Path(value).is_absolute():
            raise ValueError("workspace paths must be absolute")
        return value


class ExecutorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    socket_path: str | None = None
    max_concurrency: int = Field(default=2, ge=1, le=16)
    submission_timeout_seconds: int = Field(default=5, ge=1, le=30)

    @field_validator("socket_path")
    @classmethod
    def require_absolute_socket_path(cls, value: str | None) -> str | None:
        if value is not None and not Path(value).is_absolute():
            raise ValueError("executor socket path must be absolute")
        return value


class RunRetention(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed_days: int | None = Field(default=None, ge=1, le=3650)


class TaskRetention(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archived_days: int | None = Field(default=None, ge=1, le=3650)


class Retention(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runs: RunRetention = Field(default_factory=RunRetention)
    tasks: TaskRetention = Field(default_factory=TaskRetention)


class ToolSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=63)
    type: Literal["filesystem", "bundled"] = "filesystem"
    path: str | None = Field(default=None, min_length=1)
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not _SOURCE_ID.fullmatch(value):
            raise ValueError("invalid tool source ID")
        return value

    @model_validator(mode="after")
    def validate_provider(self) -> "ToolSource":
        if self.type == "filesystem":
            if self.path is None:
                raise ValueError("filesystem tool sources require path")
            if not Path(self.path).is_absolute():
                raise ValueError("tool source paths must be absolute")
        elif self.path is not None:
            raise ValueError("bundled tool sources must not configure path")
        return self


class ToolingRegistrySource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["markdown"] = "markdown"
    path: str = Field(min_length=1)
    enabled: bool = True

    @field_validator("path")
    @classmethod
    def require_absolute_path(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("tooling registry path must be absolute")
        return value


class Sources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tools: list[ToolSource] = Field(default_factory=list)
    skills: list[SkillSource] = Field(default_factory=list)
    tooling_registry: ToolingRegistrySource | None = None

    @model_validator(mode="after")
    def require_unique_source_ids(self) -> "Sources":
        for label, sources in (("tool", self.tools), ("skill", self.skills)):
            ids = [source.id for source in sources]
            duplicates = sorted({source_id for source_id in ids if ids.count(source_id) > 1})
            if duplicates:
                raise ValueError(f"duplicate {label} source IDs: {', '.join(duplicates)}")
        return self


class HermesSkillState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["remote", "snapshot"] = "remote"
    target: str | None = Field(default=None, min_length=1, max_length=63)
    python_executable: str | None = Field(default=None, min_length=1)
    config_path: str | None = Field(default=None, min_length=1)
    repo_path: str | None = Field(default=None, min_length=1)
    consumer_platform: str | None = Field(default=None, min_length=1, max_length=64)
    timeout_seconds: int = Field(default=15, ge=1, le=60)
    snapshot_path: str | None = Field(default=None, min_length=1)

    @field_validator("python_executable", "config_path", "repo_path", "snapshot_path")
    @classmethod
    def require_absolute_paths(cls, value: str | None) -> str | None:
        if value is not None and not Path(value).is_absolute():
            raise ValueError("Hermes skill-state paths must be absolute")
        return value

    @model_validator(mode="after")
    def validate_mode(self) -> "HermesSkillState":
        if self.mode == "snapshot":
            if self.snapshot_path is None:
                raise ValueError("snapshot Hermes skill state requires snapshot_path")
            remote_values = (
                self.target,
                self.python_executable,
                self.config_path,
                self.repo_path,
                self.consumer_platform,
            )
            if any(value is not None for value in remote_values):
                raise ValueError(
                    "snapshot Hermes skill state must not configure remote projection fields"
                )
            return self
        required = {
            "target": self.target,
            "python_executable": self.python_executable,
            "config_path": self.config_path,
            "repo_path": self.repo_path,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            raise ValueError(f"remote Hermes skill state requires: {', '.join(missing)}")
        return self


class SkillSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=63)
    type: Literal["filesystem", "hermes"] = "filesystem"
    path: str = Field(min_length=1)
    additional_paths: list[str] = Field(default_factory=list)
    enabled: bool = True
    os_platform: Literal["linux", "macos", "windows"] | None = None
    active_environments: list[str] = Field(default_factory=list)
    state: HermesSkillState | None = None

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not _SOURCE_ID.fullmatch(value):
            raise ValueError("invalid skill source ID")
        return value

    @field_validator("path")
    @classmethod
    def require_absolute_path(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("skill source paths must be absolute")
        return value

    @field_validator("additional_paths")
    @classmethod
    def require_absolute_additional_paths(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in values:
            value = str(raw).strip()
            if not value:
                continue
            if not Path(value).is_absolute():
                raise ValueError("additional skill source paths must be absolute")
            if value not in seen:
                seen.add(value)
                normalized.append(value)
        return normalized

    @field_validator("active_environments")
    @classmethod
    def normalize_environments(cls, values: list[str]) -> list[str]:
        normalized = sorted({str(value).strip().lower() for value in values if str(value).strip()})
        invalid = [value for value in normalized if not _CAPABILITY.fullmatch(value)]
        if invalid:
            raise ValueError(f"invalid active environments: {', '.join(invalid)}")
        return normalized

    @model_validator(mode="after")
    def validate_provider(self) -> "SkillSource":
        if self.type == "hermes" and self.state is None:
            raise ValueError("Hermes skill sources require a state projection")
        if self.type == "filesystem" and self.state is not None:
            raise ValueError("filesystem skill sources must not configure Hermes state")
        if self.type != "hermes" and self.additional_paths:
            raise ValueError("additional skill source paths are supported only for Hermes sources")
        if self.path in self.additional_paths:
            raise ValueError("additional skill source paths must not repeat the primary path")
        return self


class SSHConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str | None = Field(default=None, min_length=1, max_length=255)
    port: int = Field(default=22, ge=1, le=65_535)
    user: str = Field(pattern=r"^[a-z_][a-z0-9_-]*[$]?$", min_length=1, max_length=64)
    identity_file: str = Field(min_length=1)
    known_hosts_file: str = Field(min_length=1)

    @field_validator("identity_file", "known_hosts_file")
    @classmethod
    def require_absolute_paths(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("SSH file paths must be absolute")
        return value

    @field_validator("host")
    @classmethod
    def reject_unsafe_host_text(cls, value: str | None) -> str | None:
        if value is not None and (any(character.isspace() for character in value) or "\x00" in value):
            raise ValueError("host must not contain whitespace or NUL bytes")
        return value


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=100)
    transport: Literal["ssh"] = "ssh"
    capabilities: list[str] = Field(default_factory=list)
    enabled: bool = True
    connect_timeout_seconds: int | None = Field(default=None, ge=1, le=60)
    max_timeout_seconds: int | None = Field(default=None, ge=1, le=900)
    max_synchronous_timeout_seconds: int | None = Field(default=None, ge=1, le=900)
    max_output_bytes: int | None = Field(default=None, ge=1_024, le=1_048_576)
    max_heavy_concurrency: int | None = Field(default=None, ge=1, le=16)
    heavy_command_wrapper: str | None = None
    ssh: SSHConfig

    @field_validator("heavy_command_wrapper")
    @classmethod
    def validate_heavy_wrapper(cls, value: str | None) -> str | None:
        if value is not None and (not re.fullmatch(r"/[A-Za-z0-9._/-]+", value)
                                  or ".." in Path(value).parts):
            raise ValueError("heavy command wrapper must be an absolute executable path")
        return value

    @field_validator("capabilities")
    @classmethod
    def validate_capabilities(cls, values: list[str]) -> list[str]:
        normalized = sorted(set(values))
        invalid = [value for value in normalized if not _CAPABILITY.fullmatch(value)]
        if invalid:
            raise ValueError(f"invalid capabilities: {', '.join(invalid)}")
        return normalized

    @model_validator(mode="after")
    def require_host_when_enabled(self) -> "Target":
        if self.heavy_command_wrapper is not None and "linux" not in self.capabilities:
            raise ValueError("heavy command wrapper requires a Linux target")
        if self.enabled and not self.ssh.host:
            raise ValueError("enabled targets require an SSH host")
        return self


class Topology(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str = Field(min_length=1, max_length=63)
    primary_node_id: str = Field(min_length=1, max_length=63)
    # A declared mode cannot contradict the already-established node identity.
    mode: Literal["active", "passive"] | None = None
    # A reference to an existing SSH target, not a second host/credential definition.
    primary_target: str | None = None

    @property
    def effective_mode(self) -> Literal["active", "passive"]:
        if self.mode is not None:
            return self.mode
        return "active" if self.node_id == self.primary_node_id else "passive"

    @model_validator(mode="after")
    def validate_mode_identity(self) -> "Topology":
        inferred = "active" if self.node_id == self.primary_node_id else "passive"
        if self.mode is not None and self.mode != inferred:
            raise ValueError("topology mode contradicts primary node identity")
        if self.primary_target is not None and not _TARGET_ID.fullmatch(self.primary_target):
            raise ValueError("invalid primary target ID")
        if self.primary_target is not None and inferred == "active":
            raise ValueError("active topology does not use a primary target")
        return self

    @field_validator("node_id", "primary_node_id")
    @classmethod
    def validate_node_ids(cls, value: str) -> str:
        if not _TARGET_ID.fullmatch(value):
            raise ValueError("invalid topology node ID")
        return value


class ReachConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    topology: Topology | None = None
    workspace: Workspace
    defaults: Defaults = Field(default_factory=Defaults)
    executor: ExecutorConfig = Field(default_factory=ExecutorConfig)
    retention: Retention = Field(default_factory=Retention)
    sources: Sources = Field(default_factory=Sources)
    targets: dict[str, Target]

    @model_validator(mode="after")
    def validate_target_ids(self) -> "ReachConfig":
        if not self.targets:
            raise ValueError("at least one target is required")
        invalid = sorted(target_id for target_id in self.targets if not _TARGET_ID.fullmatch(target_id))
        if invalid:
            raise ValueError(f"invalid target IDs: {', '.join(invalid)}")
        if self.topology is not None and self.topology.primary_target is not None:
            primary = self.targets.get(self.topology.primary_target)
            if primary is None or not primary.enabled:
                raise ValueError("primary target must refer to an enabled existing SSH target")
        unknown_state_targets = sorted(
            {
                source.state.target
                for source in self.sources.skills
                if source.type == "hermes"
                and source.state is not None
                and source.state.mode == "remote"
                and source.state.target not in self.targets
            }
        )
        if unknown_state_targets:
            raise ValueError(
                f"unknown Hermes skill-state targets: {', '.join(unknown_state_targets)}"
            )
        if (
            self.defaults.max_synchronous_timeout_seconds is not None
            and self.defaults.max_synchronous_timeout_seconds > self.defaults.max_timeout_seconds
        ):
            raise ValueError("default synchronous timeout cannot exceed the execution timeout")
        for target_id, target in self.targets.items():
            if self.resolved_max_synchronous_timeout(target) > self.resolved_max_timeout(target):
                raise ValueError(
                    f"target {target_id} synchronous timeout cannot exceed the execution timeout"
                )
        return self

    def enabled_target(self, target_id: str) -> Target:
        target = self.targets.get(target_id)
        if target is None:
            raise ValueError(f"unknown target: {target_id}")
        if not target.enabled:
            raise ValueError(f"target is disabled: {target_id}")
        return target

    def resolved_connect_timeout(self, target: Target) -> int:
        return target.connect_timeout_seconds or self.defaults.connect_timeout_seconds

    def resolved_max_timeout(self, target: Target) -> int:
        return target.max_timeout_seconds or self.defaults.max_timeout_seconds

    def resolved_max_synchronous_timeout(self, target: Target) -> int:
        return (
            target.max_synchronous_timeout_seconds
            or self.defaults.max_synchronous_timeout_seconds
            or self.resolved_max_timeout(target)
        )

    def resolved_max_output(self, target: Target) -> int:
        return target.max_output_bytes or self.defaults.max_output_bytes


def load_config(path: str | Path | None = None) -> ReachConfig:
    configured_path = path if path is not None else os.environ.get("REACH_CONFIG")
    if configured_path is None or not str(configured_path).strip():
        raise RuntimeError("REACH_CONFIG is not set")

    config_path = Path(configured_path)
    try:
        payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Hypershell Reach config not found: {config_path}") from exc
    except IsADirectoryError as exc:
        raise RuntimeError(f"Hypershell Reach config is not a file: {config_path}") from exc
    except PermissionError as exc:
        raise RuntimeError(f"Hypershell Reach config is not readable: {config_path}") from exc
    except yaml.YAMLError as exc:
        raise RuntimeError(f"Hypershell Reach config is invalid YAML: {exc}") from exc

    try:
        return ReachConfig.model_validate(payload)
    except ValidationError as exc:
        raise RuntimeError(f"Hypershell Reach config failed validation: {exc}") from exc
