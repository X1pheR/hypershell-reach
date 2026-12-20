from __future__ import annotations

import asyncio
import json
import time
import traceback
from collections.abc import Sequence
from typing import Any, Literal

import mcp.types as types
from mcp.server import Server
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .candidates import (
    CandidateOwnership,
    CandidateProblem,
    CandidateProposal,
    CandidateReference,
    CandidateState,
    CandidateStore,
)
from .config import ReachConfig, load_config
from .execution import acquire_execution_lease, run_ssh
from .executor import ExecutorService, ExecutionSubmission, cancel_execution, submit_execution
from .hermes_snapshot import build_snapshot_payload, parse_snapshot_payload
from .managed_tools import build_script_command, ensure_target_compatible, load_tool_registry
from .skills import (
    HermesState,
    SkillRegistry,
    SkillSourcesSnapshot,
    build_skill_registry,
    list_skill_files,
    read_skill_file,
    skill_source_content_fingerprint,
    skill_sources_config_signature,
    skill_sources_probe_unchanged,
    skill_sources_snapshot,
)
from .runs import (
    PURPOSE_MAX_LENGTH,
    RESULT_REF_MAX_LENGTH,
    RunExecutionClass,
    RunOperation,
    RunStatus,
    RunStore,
    normalize_result_ref,
    normalize_run_purpose,
)
from .tasks import TaskContinuity, TaskStatus, TaskStore
from .tooling_registry import ToolingRegistry

app = Server("hypershell-reach")
_config: ReachConfig
_run_store_instance: RunStore | None = None
_task_store_instance: TaskStore | None = None
_candidate_store_instance: CandidateStore | None = None
_executor_service: ExecutorService | None = None
_skill_registry_cache: SkillRegistry | None = None
_skill_registry_cache_at = 0.0
_skill_registry_cache_config_signature: str | None = None
_skill_registry_cache_source_snapshot: SkillSourcesSnapshot | None = None
_skill_registry_lock = asyncio.Lock()
SKILL_REGISTRY_CACHE_TTL_SECONDS = 60.0


PURPOSE_DESCRIPTION = (
    "Human-readable reason why this execution exists. Describe intent, not implementation: "
    "do not include command text, shell/script bodies, argument values, environment values, "
    "credentials, tokens, or other secrets. One printable line, 1..512 characters after trimming."
)

RESULT_REF_DESCRIPTION = (
    "Optional stable non-secret reference to the bounded report or state published by this "
    "execution. Reach persists only this pointer, never referenced content. One printable line, "
    "1..512 characters after trimming."
)


class AgentExecutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: str = Field(
        min_length=1,
        max_length=PURPOSE_MAX_LENGTH,
        description=PURPOSE_DESCRIPTION,
    )
    result_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=RESULT_REF_MAX_LENGTH,
        description=RESULT_REF_DESCRIPTION,
    )
    execution_class: RunExecutionClass = Field(
        default="normal",
        description="Execution resource class. Use heavy only for workloads that should obey a target heavy-concurrency limit.",
    )
    task_lease_id: str | None = Field(
        default=None,
        pattern=r"^tlease-[0-9a-f]{32}$",
        description="Matching active Task execution lease when the linked Task is leased.",
    )

    @field_validator("purpose", mode="before")
    @classmethod
    def validate_purpose(cls, value: object) -> object:
        return normalize_run_purpose(value)

    @field_validator("result_ref", mode="before")
    @classmethod
    def validate_result_ref(cls, value: object) -> object:
        if value is None:
            return None
        return normalize_result_ref(value)


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SkillCatalogInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh: bool = False
    query: str | None = Field(default=None, min_length=1, max_length=256)


class SkillGetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_id: str = Field(min_length=3, max_length=190)
    max_bytes: int = Field(default=131_072, ge=1, le=131_072)
    refresh: bool = False


class SkillReadFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_id: str = Field(min_length=3, max_length=190)
    relative_path: str = Field(min_length=1, max_length=4_096)
    offset: int = Field(default=0, ge=0)
    max_bytes: int = Field(default=65_536, ge=1, le=131_072)
    refresh: bool = False


class CommandInput(AgentExecutionInput):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(min_length=1, max_length=63)
    command: str = Field(min_length=1, max_length=65_536)
    timeout_seconds: int = Field(default=45, ge=1, le=900)
    task_id: str | None = Field(default=None, min_length=1, max_length=128)


class ShellInput(AgentExecutionInput):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(min_length=1, max_length=63)
    interpreter: Literal["sh", "bash"] = "sh"
    script: str = Field(min_length=1, max_length=262_144)
    timeout_seconds: int = Field(default=90, ge=1, le=900)
    task_id: str | None = Field(default=None, min_length=1, max_length=128)


class GetScriptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_id: str = Field(min_length=3, max_length=190)


class RunScriptInput(AgentExecutionInput):
    model_config = ConfigDict(extra="forbid")

    script_id: str = Field(min_length=3, max_length=190)
    target: str = Field(min_length=1, max_length=63)
    arguments: dict[str, Any] = Field(default_factory=dict)
    task_id: str | None = Field(default=None, min_length=1, max_length=128)


class ListRunsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: RunStatus | None = None
    task_id: str | None = Field(default=None, min_length=1, max_length=128)
    limit: int = Field(default=100, ge=1, le=500)


class GetRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=128)


class AwaitRunTerminalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=128)
    max_wait_seconds: int = Field(ge=0, le=90)


class RetainRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=128)
    retained: bool


class CancelRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=128)
    confirm: bool = False
    task_lease_id: str | None = Field(default=None, pattern=r"^tlease-[0-9a-f]{32}$")


class ListTasksInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: TaskStatus | None = None
    include_archived: bool = False
    limit: int = Field(default=100, ge=1, le=500)


class GetTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)


class CreateTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    objective: str = Field(min_length=1, max_length=4_000)
    project_ref: str | None = Field(default=None, min_length=1, max_length=256)
    next_action: str | None = Field(default=None, min_length=1, max_length=2_000)
    continuity: TaskContinuity = Field(default_factory=TaskContinuity)
    retained: bool = False


class UpdateTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    expected_revision: int | None = Field(default=None, ge=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    objective: str | None = Field(default=None, min_length=1, max_length=4_000)
    project_ref: str | None = Field(default=None, min_length=1, max_length=256)
    clear_project_ref: bool = False
    status: Literal["active", "partial", "blocked", "on-hold", "completed", "cancelled"] | None = None
    next_action: str | None = Field(default=None, min_length=1, max_length=2_000)
    clear_next_action: bool = False
    continuity: TaskContinuity | None = None
    reconcile_mutation: str | None = Field(default=None, min_length=1, max_length=900)
    retained: bool | None = None
    task_lease_id: str | None = Field(default=None, pattern=r"^tlease-[0-9a-f]{32}$")


class CloseTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    status: Literal["completed", "cancelled"]
    expected_revision: int | None = Field(default=None, ge=0)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    objective: str | None = Field(default=None, min_length=1, max_length=4_000)
    project_ref: str | None = Field(default=None, min_length=1, max_length=256)
    clear_project_ref: bool = False
    next_action: str | None = Field(default=None, min_length=1, max_length=2_000)
    clear_next_action: bool = False
    continuity: TaskContinuity | None = None
    retained: bool | None = None
    task_lease_id: str | None = Field(default=None, pattern=r"^tlease-[0-9a-f]{32}$")


class ArchiveTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)


class AcquireTaskLeaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    executor_id: str = Field(min_length=1, max_length=256)
    scope: str = Field(min_length=1, max_length=512)
    lease_seconds: int = Field(ge=30, le=3600)


class RefreshTaskLeaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    lease_id: str = Field(pattern=r"^tlease-[0-9a-f]{32}$")
    lease_seconds: int = Field(ge=30, le=3600)


class ReleaseTaskLeaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    lease_id: str = Field(pattern=r"^tlease-[0-9a-f]{32}$")


class ListCandidatesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: CandidateState | None = None
    limit: int = Field(default=100, ge=1, le=500)


class GetCandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=2, max_length=64)


class CreateCandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str | None = Field(default=None, min_length=2, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    problem: CandidateProblem
    proposal: CandidateProposal
    ownership: CandidateOwnership
    promotion_rationale: str = Field(min_length=1, max_length=2_000)


class UpdateCandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=2, max_length=64)
    expected_revision: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    problem: CandidateProblem | None = None
    proposal: CandidateProposal | None = None
    ownership: CandidateOwnership | None = None
    promotion_rationale: str | None = Field(default=None, min_length=1, max_length=2_000)

    @model_validator(mode="after")
    def require_change(self) -> "UpdateCandidateInput":
        if all(
            value is None
            for value in (
                self.title,
                self.problem,
                self.proposal,
                self.ownership,
                self.promotion_rationale,
            )
        ):
            raise ValueError("candidate update requires at least one content change")
        return self


class RecordCandidateOccurrenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=2, max_length=64)
    expected_revision: int = Field(ge=1)


class ApproveCandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=2, max_length=64)
    expected_revision: int = Field(ge=1)
    approval_rationale: str = Field(min_length=1, max_length=2_000)


class CandidateReasonInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=2, max_length=64)
    expected_revision: int = Field(ge=1)
    rationale: str = Field(min_length=1, max_length=2_000)


class LinkCandidateTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=2, max_length=64)
    expected_revision: int = Field(ge=1)
    task_id: str = Field(min_length=1, max_length=128)


class CompleteCandidateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=2, max_length=64)
    expected_revision: int = Field(ge=1)
    outcome: Literal["implemented", "automated"]
    completion_rationale: str = Field(min_length=1, max_length=2_000)
    final_reference: CandidateReference


def _target_runtime(
    target_id: str,
    requested_timeout: int,
    *,
    synchronous: bool = True,
) -> tuple[Any, int, int]:
    target = _config.enabled_target(target_id)
    max_timeout = _config.resolved_max_timeout(target)
    if requested_timeout > max_timeout:
        raise ValueError(
            f"timeout_seconds exceeds configured maximum for {target_id}: {max_timeout}"
        )
    if synchronous:
        max_synchronous = _config.resolved_max_synchronous_timeout(target)
        if requested_timeout > max_synchronous:
            raise ValueError(
                f"timeout_seconds exceeds configured synchronous maximum for {target_id}: "
                f"{max_synchronous}; use start_command/start_shell/start_script for longer work"
            )
    return (
        target,
        _config.resolved_connect_timeout(target),
        _config.resolved_max_output(target),
    )


def _tool_registry():
    return load_tool_registry(_config.sources.tools)


def _run_store() -> RunStore:
    global _run_store_instance
    if _run_store_instance is None:
        _run_store_instance = RunStore(
            _config.workspace.runs,
            database=_config.workspace.database,
            completed_days=_config.retention.runs.completed_days,
            reconcile_modes={"sync"},
        )
        _run_store_instance.cleanup()
    return _run_store_instance


def _task_store() -> TaskStore:
    global _task_store_instance
    if _task_store_instance is None:
        _task_store_instance = TaskStore(
            _config.workspace.tasks,
            _config.workspace.trash,
            database=_config.workspace.database,
            archived_days=_config.retention.tasks.archived_days,
        )
        _task_store_instance.repair()
        _task_store_instance.cleanup()
    return _task_store_instance


def set_executor_service(service: ExecutorService | None) -> None:
    global _executor_service
    _executor_service = service


async def _submit_async_execution(submission: ExecutionSubmission) -> dict[str, object]:
    if _executor_service is not None:
        return _executor_service.submit(submission)
    return await submit_execution(_config, submission)


async def _cancel_async_execution(run_id: str) -> dict[str, object]:
    if _executor_service is not None:
        return await _executor_service.cancel(run_id)
    return await cancel_execution(_config, run_id)


async def _await_terminal_execution(
    run_id: str, *, max_wait_seconds: int
) -> dict[str, object]:
    if _executor_service is not None:
        return await _executor_service.await_terminal(
            run_id, max_wait_seconds=max_wait_seconds
        )

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_wait_seconds
    while True:
        record = _run_store().get(run_id)
        if record.status != "running":
            return {
                "run_id": record.id,
                "status": record.status,
                "terminal": True,
                "result_summary": record.result_summary,
                "reconciliation": {"status": "not-needed"},
            }
        remaining = deadline - loop.time()
        if remaining <= 0:
            return {
                "run_id": record.id,
                "status": record.status,
                "terminal": False,
                "result_summary": record.result_summary,
                "reconciliation": {
                    "status": "not-attempted",
                    "reason": "NoAuthoritativeOwnerEvidence",
                },
            }
        await asyncio.sleep(min(0.05, remaining))


def _candidate_store() -> CandidateStore:
    global _candidate_store_instance
    path = _config.workspace.candidates
    if path is None:
        raise ValueError("candidate store is not configured")
    if _candidate_store_instance is None or _candidate_store_instance.root != __import__("pathlib").Path(path):
        _candidate_store_instance = CandidateStore(path, database=_config.workspace.database)
    return _candidate_store_instance


def _prepare_task_execution(
    *,
    task_id: str | None,
    may_mutate: bool,
    purpose: str,
    task_lease_id: str | None = None,
) -> None:
    if task_id is None:
        return
    if may_mutate:
        _task_store().mark_mutation_pending(
            task_id,
            purpose=purpose,
            task_lease_id=task_lease_id,
        )
    else:
        _task_store().require_runnable(task_id)


async def _tracked_ssh_run(
    *,
    operation: RunOperation,
    target_id: str,
    target: Any,
    remote_command: str,
    timeout_seconds: int,
    connect_timeout_seconds: int,
    max_output_bytes: int,
    may_mutate: bool,
    purpose: str,
    result_ref: str | None = None,
    execution_class: RunExecutionClass = "normal",
    lease_root: str | None = None,
    idempotent: bool | None = None,
    task_id: str | None = None,
    task_lease_id: str | None = None,
    stdin_text: str | None = None,
    script_id: str | None = None,
    script_source: str | None = None,
    script_sha256: str | None = None,
    argument_names: list[str] | None = None,
) -> tuple[str, dict[str, object]]:
    lease = None
    if execution_class == "heavy" and target.max_heavy_concurrency is not None:
        lease = acquire_execution_lease(
            lease_root or _config.workspace.runs,
            target_id=target_id,
            execution_class=execution_class,
            max_heavy_concurrency=target.max_heavy_concurrency,
        )
    try:
        _prepare_task_execution(
            task_id=task_id,
            may_mutate=may_mutate,
            purpose=purpose,
            task_lease_id=task_lease_id,
        )
        store = _run_store()
        record = store.create(
            operation=operation,
            target=target_id,
            task_id=task_id,
            script_id=script_id,
            script_source=script_source,
            script_sha256=script_sha256,
            argument_names=argument_names,
            timeout_seconds=timeout_seconds,
            may_mutate=may_mutate,
            execution_class=execution_class,
            purpose=purpose,
            result_ref=result_ref,
            idempotent=idempotent,
        )
        try:
            execution = await run_ssh(
                target_id=target_id,
                target=target,
                remote_command=remote_command,
                timeout_seconds=timeout_seconds,
                connect_timeout_seconds=connect_timeout_seconds,
                max_output_bytes=max_output_bytes,
                stdin_text=stdin_text,
                execution_class=execution_class,
            )
        except asyncio.CancelledError:
            store.interrupt(record.id)
            raise
        except (ValueError, RuntimeError) as exc:
            store.fail_local(record.id, type(exc).__name__)
            raise
        except Exception as exc:
            store.mark_unknown(record.id, type(exc).__name__)
            raise
        else:
            store.finish(record.id, execution)
            return record.id, execution
        finally:
            current = store.get(record.id)
            if current.status == "running":
                store.mark_unknown(record.id, error_type="ServerOwnershipLost")
    finally:
        if lease is not None:
            lease.release()


def _hermes_state_from_payload(
    *,
    source_id: str,
    payload: object,
    stderr_bytes: int = 0,
) -> HermesState:
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise RuntimeError(f"unsupported Hermes skill-state projection for {source_id}")
    return HermesState(
        effective_names=frozenset(str(value) for value in payload.get("effective_names", [])),
        disabled=frozenset(str(value) for value in payload.get("disabled", [])),
        external_dirs=tuple(str(value) for value in payload.get("external_dirs", [])),
        consumer_platform=payload.get("consumer_platform"),
        stderr_bytes=stderr_bytes,
    )


async def _hermes_state(source, *, config: ReachConfig | None = None) -> HermesState:
    assert source.state is not None
    active_config = _config if config is None else config
    if source.state.mode == "snapshot":
        from pathlib import Path

        assert source.state.snapshot_path is not None
        snapshot_path = Path(source.state.snapshot_path)
        payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError(f"unsupported Hermes skill-state projection for {source.id}")
        return parse_snapshot_payload(
            payload,
            source_id=source.id,
            content_fingerprint=skill_source_content_fingerprint(source),
        )

    assert source.state.target is not None
    assert source.state.python_executable is not None
    assert source.state.config_path is not None
    assert source.state.repo_path is not None
    target = active_config.enabled_target(source.state.target)
    projector_path = __import__("pathlib").Path(__file__).with_name("hermes_state_projector.py")
    projector = projector_path.read_text(encoding="utf-8")
    import shlex

    argv = [
        source.state.python_executable,
        "-",
        "--config-path",
        source.state.config_path,
        "--repo-path",
        source.state.repo_path,
    ]
    if source.state.consumer_platform:
        argv.extend(["--consumer-platform", source.state.consumer_platform])
    result = await run_ssh(
        target_id=source.state.target,
        target=target,
        remote_command=" ".join(shlex.quote(value) for value in argv),
        timeout_seconds=source.state.timeout_seconds,
        connect_timeout_seconds=active_config.resolved_connect_timeout(target),
        max_output_bytes=min(active_config.resolved_max_output(target), 131_072),
        stdin_text=projector,
    )
    if result.get("status") != "succeeded":
        raise RuntimeError(
            f"Hermes skill-state projection failed for {source.id}: {result.get('status')}"
        )
    stdout = result.get("stdout") if isinstance(result.get("stdout"), dict) else {}
    if stdout.get("truncated"):
        raise RuntimeError(f"Hermes skill-state projection was truncated for {source.id}")
    try:
        payload = json.loads(str(stdout.get("text") or ""))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Hermes skill-state projection returned invalid JSON for {source.id}") from exc
    return _hermes_state_from_payload(
        source_id=source.id,
        payload=payload,
        stderr_bytes=(
            result.get("stderr", {}).get("bytes", 0)
            if isinstance(result.get("stderr"), dict)
            else 0
        ),
    )


async def export_hermes_snapshot(config: ReachConfig, source_id: str) -> dict[str, object]:
    source = next((source for source in config.sources.skills if source.id == source_id), None)
    if (
        source is None
        or source.type != "hermes"
        or source.state is None
        or source.state.mode != "remote"
    ):
        raise ValueError(f"snapshot export requires an existing remote Hermes skill source: {source_id}")
    state = await _hermes_state(source, config=config)
    return build_snapshot_payload(
        source_id=source.id,
        state=state,
        content_fingerprint=skill_source_content_fingerprint(source),
    )


async def _build_skill_registry() -> SkillRegistry:
    states: dict[str, HermesState] = {}
    for source in _config.sources.skills:
        if source.enabled and source.type == "hermes":
            states[source.id] = await _hermes_state(source)
    return build_skill_registry(_config.sources.skills, states)


async def _skill_registry(*, refresh: bool = False) -> SkillRegistry:
    global _skill_registry_cache, _skill_registry_cache_at
    global _skill_registry_cache_config_signature, _skill_registry_cache_source_snapshot

    def config_signature() -> str:
        return skill_sources_config_signature(_config.sources.skills)

    configured = config_signature()
    now = time.monotonic()
    if (
        not refresh
        and _skill_registry_cache is not None
        and _skill_registry_cache_config_signature == configured
        and _skill_registry_cache_source_snapshot is not None
        and now - _skill_registry_cache_at < SKILL_REGISTRY_CACHE_TTL_SECONDS
        and skill_sources_probe_unchanged(_skill_registry_cache_source_snapshot)
    ):
        return _skill_registry_cache

    async with _skill_registry_lock:
        configured = config_signature()
        now = time.monotonic()
        cached_snapshot = _skill_registry_cache_source_snapshot
        if (
            not refresh
            and _skill_registry_cache is not None
            and _skill_registry_cache_config_signature == configured
            and cached_snapshot is not None
            and now - _skill_registry_cache_at < SKILL_REGISTRY_CACHE_TTL_SECONDS
        ):
            if skill_sources_probe_unchanged(cached_snapshot):
                return _skill_registry_cache
            current_snapshot = skill_sources_snapshot(_config.sources.skills)
            if current_snapshot.fingerprint == cached_snapshot.fingerprint:
                _skill_registry_cache_source_snapshot = current_snapshot
                return _skill_registry_cache
        else:
            current_snapshot = skill_sources_snapshot(_config.sources.skills)

        for attempt in range(2):
            registry = await _build_skill_registry()
            final_configured = config_signature()
            if (
                final_configured == configured
                and skill_sources_probe_unchanged(current_snapshot)
            ):
                _skill_registry_cache = registry
                _skill_registry_cache_at = time.monotonic()
                _skill_registry_cache_config_signature = final_configured
                _skill_registry_cache_source_snapshot = current_snapshot
                return registry
            if attempt == 0:
                configured = final_configured
                current_snapshot = skill_sources_snapshot(_config.sources.skills)

        raise RuntimeError("skill sources changed during registry rebuild")


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="skills_catalog",
            description=(
                "Return compact metadata for configured Agent Skills. Freshness-checked cached "
                "state avoids repeated registry rebuilds; set refresh=true for an explicit "
                "immediate rebuild. Optionally filter by case-insensitive query terms across "
                "skill metadata; omit query for the complete catalog."
            ),
            inputSchema=SkillCatalogInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="skill_get",
            description=(
                "Return metadata, file manifest and a bounded first chunk of SKILL.md for one "
                "active source-qualified skill ID."
            ),
            inputSchema=SkillGetInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="skill_read_file",
            description=(
                "Read a bounded byte range from one supporting file inside an active skill "
                "package. Binary files return metadata without base64 content."
            ),
            inputSchema=SkillReadFileInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="tooling_candidates",
            description=(
                "Return deployment-reviewed reusable-tooling promotion candidates from the "
                "configured tooling registry. Candidate status is an explicit registry field, "
                "not inferred from prose."
            ),
            inputSchema=EmptyInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="preview_candidate_imports",
            description=(
                "Preview how explicit legacy tooling-registry candidates map to Candidate v1. "
                "Missing required facts are reported and no Candidate state is mutated."
            ),
            inputSchema=EmptyInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="list_candidates",
            description="List Hypershell Reach-owned structured Candidate records when Candidate storage is configured.",
            inputSchema=ListCandidatesInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="get_candidate",
            description="Return one Hypershell Reach-owned structured Candidate record.",
            inputSchema=GetCandidateInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="create_candidate",
            description=(
                "Create one structured Candidate proposal for its first observed occurrence; "
                "problem.recurrence_count must be 1. Omit candidate_id to allocate a collision-safe "
                "CAN-* ID server-side. This records evidence and does not authorize implementation."
            ),
            inputSchema=CreateCandidateInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
        ),
        types.Tool(
            name="update_candidate",
            description=(
                "Update Candidate proposal content using expected-revision CAS. Preserve recurrence_count; "
                "record_candidate_occurrence owns increments. Lifecycle state cannot be changed here."
            ),
            inputSchema=UpdateCandidateInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
        ),
        types.Tool(
            name="record_candidate_occurrence",
            description=(
                "Record one new distinct observed occurrence of an existing Candidate by incrementing "
                "problem.recurrence_count exactly once using expected-revision CAS. Re-reviewing the "
                "same incident is not a new occurrence. This records evidence only and does not approve "
                "or authorize implementation."
            ),
            inputSchema=RecordCandidateOccurrenceInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False),
        ),
        types.Tool(
            name="approve_candidate",
            description=(
                "Mark a Candidate approved only after explicit operator authorization to build. "
                "This call implements state mechanics; tool availability does not grant authorization."
            ),
            inputSchema=ApproveCandidateInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="block_candidate",
            description="Mark a Candidate blocked with a preserved rationale using expected-revision CAS.",
            inputSchema=CandidateReasonInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="mark_candidate_not_warranted",
            description="Mark a Candidate not-warranted with a preserved rationale using expected-revision CAS.",
            inputSchema=CandidateReasonInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="link_candidate_task",
            description="Link an approved Candidate to an existing Hypershell Reach implementation Task using stable IDs only.",
            inputSchema=LinkCandidateTaskInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="complete_candidate",
            description="Mark an approved Candidate implemented or automated and persist its final managed-tool or capability reference.",
            inputSchema=CompleteCandidateInput.model_json_schema(),
            annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        types.Tool(
            name="list_targets",
            description=(
                "List configured Hypershell Reach target IDs, capabilities and execution limits. "
                "Connection addresses, usernames and credential paths are not returned."
            ),
            inputSchema=EmptyInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="list_scripts",
            description=(
                "List registered managed scripts and compact execution metadata from configured "
                "bundled and filesystem sources."
            ),
            inputSchema=EmptyInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="get_script",
            description=(
                "Return metadata for one registered managed script, including typed arguments "
                "and source provenance. Script source code is not returned."
            ),
            inputSchema=GetScriptInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="list_runs",
            description=(
                "List persisted Hypershell Reach execution records with execution purpose and bounded result "
                "summary when present. Historical records may return purpose=null and "
                "result_summary=null. Run records never contain command text, scripts, argument "
                "values, environment values or output content."
            ),
            inputSchema=ListRunsInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="get_run",
            description=(
                "Return one persisted Hypershell Reach execution record. New agent-initiated records include "
                "purpose and a bounded server-generated result_summary; historical records may "
                "return null for both. Raw execution content is never persisted."
            ),
            inputSchema=GetRunInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="await_run_terminal",
            description=(
                "Wait for one existing Hypershell Reach Run to become terminal for at most "
                "max_wait_seconds. This never submits, replays or cancels remote work. When the "
                "live executor has authoritative evidence that an async running record has lost "
                "ownership, Reach reconciles that stale bookkeeping state once and reports it."
            ),
            inputSchema=AwaitRunTerminalInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="set_run_retained",
            description=(
                "Set or clear the retention override for one run record. This changes only local "
                "Hypershell Reach state and does not execute a remote operation."
            ),
            inputSchema=RetainRunInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="list_tasks",
            description=(
                "List Hypershell Reach task-continuity records. Tasks are local continuity state, not "
                "projects or execution authorization."
            ),
            inputSchema=ListTasksInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="get_task",
            description="Return one Hypershell Reach task-continuity record.",
            inputSchema=GetTaskInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="acquire_task_lease",
            description=(
                "Acquire the bounded exclusive execution lease for one open Task. "
                "If another unexpired executor owns the Task, return acquired=false "
                "and the current owner state without changing Task content."
            ),
            inputSchema=AcquireTaskLeaseInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="refresh_task_lease",
            description=(
                "Refresh the matching active Task execution lease for a bounded lifetime. "
                "This changes ownership metadata only and never reconciles pending mutation."
            ),
            inputSchema=RefreshTaskLeaseInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="release_task_lease",
            description=(
                "Release the matching active Task execution lease for explicit handoff. "
                "This changes ownership metadata only and never clears Task blockers."
            ),
            inputSchema=ReleaseTaskLeaseInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="create_task",
            description=(
                "Create durable local continuity state for substantial or interruption-prone "
                "work, or return an equivalent open Task when the normalized continuity identity "
                "already exists. This does not execute a remote operation."
            ),
            inputSchema=CreateTaskInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="update_task",
            description=(
                "Update one current Hypershell Reach task record. Continuity fields are merge-patched: "
                "omitted fields are preserved and explicitly supplied values replace that field. "
                "Use reconcile_mutation with postcondition evidence to clear Reach's generated "
                "pending-mutation blocker. Terminal task status cannot be reopened."
            ),
            inputSchema=UpdateTaskInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=False,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="close_task",
            description=(
                "Atomically close one Hypershell Reach task as completed or cancelled, persist the final "
                "record, and move it from the active root to the archive root. Completed closure fails "
                "while next_action or continuity blockers remain. Retries of the same committed final "
                "state are idempotent."
            ),
            inputSchema=CloseTaskInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="archive_task",
            description=(
                "Backward-compatible archival helper for terminal tasks. New callers should use "
                "close_task or set a terminal status through update_task, both of which own closure."
            ),
            inputSchema=ArchiveTaskInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        ),
        types.Tool(
            name="run_readonly_script",
            description=(
                "Run exactly one registered read-only and idempotent managed script. "
                "The registry is checked server-side before dispatch: scripts with "
                "mutating=true or idempotent=false are rejected, not downgraded. "
                "Inputs use the script's typed argument contract, never arbitrary shell "
                "or source paths. A script with a timeout beyond the synchronous "
                "limit requires start_readonly_script. purpose explains why the check "
                "exists, never a command, secret or argument value; one printable line "
                "up to 512 characters."
            ),
            inputSchema=RunScriptInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="start_readonly_script",
            description=(
                "Start a registered read-only and idempotent managed script as a "
                "durable asynchronous Run. Reject mutating or non-idempotent scripts "
                "before submission. Use get_run to observe the terminal result. "
                "No arbitrary command, source file or environment passthrough. "
                "purpose explains why the inspection exists, never a secret, command "
                "or argument value; one printable line up to 512 characters."
            ),
            inputSchema=RunScriptInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="run_script",
            description=(
                "Run one registered managed script on a compatible configured target. purpose "
                "must explain why the execution exists, not repeat implementation details, and "
                "must not contain commands, script bodies, argument values, environment values or "
                "secrets; it is one printable line of at most 512 characters after trimming. "
                "The caller supplies a script ID and typed argument object, never a filesystem "
                "path, raw argv or arbitrary environment."
            ),
            inputSchema=RunScriptInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                idempotentHint=False,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="start_script",
            description=(
                "Submit one registered managed script for durable asynchronous execution and return "
                "a Run ID immediately. The managed-tool registry still owns script content, typed "
                "arguments, target capabilities, timeout, mutation and idempotency metadata. The "
                "executor owns accepted work independently of the MCP request; use get_run/list_runs "
                "to poll terminal state. purpose must explain why the execution exists and remain "
                "secret-free, one printable line of at most 512 characters."
            ),
            inputSchema=RunScriptInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                idempotentHint=False,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="cancel_run",
            description=(
                "Explicitly cancel one running asynchronous Hypershell Reach Run owned by the executor. "
                "Requires confirm=true. Caller or MCP transport disconnection never implies "
                "cancellation; repeated cancellation of an already terminal Run is safe and does "
                "not execute work again."
            ),
            inputSchema=CancelRunInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                idempotentHint=True,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="run_command",
            description=(
                "Run one non-interactive command on a configured target. purpose must explain "
                "why the execution exists, not repeat implementation details, and must not contain "
                "command text, argument values, environment values or secrets; it is one printable "
                "line of at most 512 characters after trimming. The server enforces strict host-key "
                "checking, key-only SSH, no forwarding, bounded output and a bounded timeout. "
                "Commands are never retried automatically."
            ),
            inputSchema=CommandInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                idempotentHint=False,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="start_command",
            description=(
                "Submit one non-interactive command for durable asynchronous execution on a configured "
                "target and return a Run ID immediately. The executor owns accepted work independently "
                "of the MCP request; use get_run/list_runs to poll terminal state. purpose must explain "
                "why the execution exists and remain secret-free, one printable line of at most 512 "
                "characters. Use this when the requested "
                "execution can outlive the configured synchronous transport-safe ceiling."
            ),
            inputSchema=CommandInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                idempotentHint=False,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="start_shell",
            description=(
                "Submit bounded sh or bash input for durable asynchronous execution and return a Run "
                "ID immediately. The executor owns accepted work independently of the MCP request; "
                "use get_run/list_runs to poll terminal state. purpose must explain why the execution "
                "exists and remain secret-free, one printable line of at most 512 characters. Use this "
                "when shell work can outlive the configured synchronous "
                "transport-safe ceiling."
            ),
            inputSchema=ShellInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                idempotentHint=False,
                openWorldHint=True,
            ),
        ),
        types.Tool(
            name="run_shell",
            description=(
                "Run bounded sh or bash input over SSH stdin on a configured target. purpose must "
                "explain why the execution exists, not repeat implementation details, and must not "
                "contain command text, shell/script bodies, argument values, environment values or "
                "secrets; it is one printable line of at most 512 characters after trimming. Use "
                "this for loops, here-documents or multi-step shell input. Scripts are never retried."
            ),
            inputSchema=ShellInput.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=True,
                idempotentHint=False,
                openWorldHint=True,
            ),
        ),
    ]


@app.call_tool()
async def call_tool(
    name: str, arguments: Any
) -> Sequence[types.TextContent | types.ImageContent | types.EmbeddedResource]:
    if arguments is None:
        arguments = {}

    try:
        if name == "skills_catalog":
            args = SkillCatalogInput(**arguments)
            registry = await _skill_registry(refresh=args.refresh)
            summaries = [skill.catalog_summary() for skill in registry.list()]
            total_count = len(summaries)
            if args.query is not None:
                terms = args.query.casefold().split()
                if not terms:
                    raise ValueError("skill catalog query must contain a search term")
                matches = []
                for summary in summaries:
                    searchable = " ".join(
                        str(value) for value in summary.values() if value is not None
                    ).casefold()
                    if all(term in searchable for term in terms):
                        matches.append(summary)
                summaries = matches
            result = {
                "skills": summaries,
                "categories": sorted({item["category"] for item in summaries if item["category"]}),
                "count": len(summaries),
                "catalog_revision": registry.catalog_revision(),
                "hint": (
                    "Use skill_get(skill_id) for full skill content. Reuse this catalog within "
                    "the conversation; use refresh=true only after a known skill-state change."
                ),
            }
            if args.query is not None:
                result["total_count"] = total_count
                result["hint"] = (
                    "Filtered skill metadata; omit query for the complete catalog. "
                    "Use skill_get(skill_id) for full skill content."
                )
        elif name == "skill_get":
            args = SkillGetInput(**arguments)
            registry = await _skill_registry(refresh=args.refresh)
            skill = registry.get(args.skill_id)
            content = read_skill_file(skill, "SKILL.md", offset=0, max_bytes=args.max_bytes)
            result = {
                **skill.summary(),
                "frontmatter": skill.frontmatter,
                "provenance_details": skill.provenance_details,
                "relative_dir": skill.relative_dir,
                "sha256": skill.sha256,
                "bytes": skill.bytes,
                "files": list_skill_files(skill),
                "skill_md": content,
            }
        elif name == "skill_read_file":
            args = SkillReadFileInput(**arguments)
            registry = await _skill_registry(refresh=args.refresh)
            skill = registry.get(args.skill_id)
            result = read_skill_file(
                skill,
                args.relative_path,
                offset=args.offset,
                max_bytes=args.max_bytes,
            )
        elif name == "tooling_candidates":
            EmptyInput(**arguments)
            source = _config.sources.tooling_registry
            if source is None or not source.enabled:
                result = {"configured": False, "candidates": [], "count": 0}
            else:
                candidates = ToolingRegistry(source.path).candidates()
                result = {
                    "configured": True,
                    "candidates": [candidate.summary() for candidate in candidates],
                    "count": len(candidates),
                }
        elif name == "preview_candidate_imports":
            EmptyInput(**arguments)
            source = _config.sources.tooling_registry
            if source is None or not source.enabled:
                result = {
                    "configured": False,
                    "source_schema": "tooling-registry-v1",
                    "target_schema": "candidate-v1",
                    "drafts": [],
                    "count": 0,
                }
            else:
                drafts = ToolingRegistry(source.path).candidate_import_drafts()
                result = {
                    "configured": True,
                    "source_schema": "tooling-registry-v1",
                    "target_schema": "candidate-v1",
                    "drafts": [draft.model_dump(mode="json") for draft in drafts],
                    "count": len(drafts),
                }
        elif name == "list_candidates":
            args = ListCandidatesInput(**arguments)
            if _config.workspace.candidates is None:
                result = {"configured": False, "candidates": [], "count": 0}
            else:
                candidates = _candidate_store().list(state=args.state, limit=args.limit)
                result = {
                    "configured": True,
                    "candidates": [candidate.model_dump(mode="json") for candidate in candidates],
                    "count": len(candidates),
                }
        elif name == "get_candidate":
            args = GetCandidateInput(**arguments)
            result = _candidate_store().get(args.candidate_id).model_dump(mode="json")
        elif name == "create_candidate":
            args = CreateCandidateInput(**arguments)
            result = _candidate_store().create(
                candidate_id=args.candidate_id,
                title=args.title,
                problem=args.problem,
                proposal=args.proposal,
                ownership=args.ownership,
                promotion_rationale=args.promotion_rationale,
            ).model_dump(mode="json")
        elif name == "update_candidate":
            args = UpdateCandidateInput(**arguments)
            result = _candidate_store().update(
                args.candidate_id,
                expected_revision=args.expected_revision,
                title=args.title,
                problem=args.problem,
                proposal=args.proposal,
                ownership=args.ownership,
                promotion_rationale=args.promotion_rationale,
            ).model_dump(mode="json")
        elif name == "record_candidate_occurrence":
            args = RecordCandidateOccurrenceInput(**arguments)
            result = _candidate_store().record_occurrence(
                args.candidate_id,
                expected_revision=args.expected_revision,
            ).model_dump(mode="json")
        elif name == "approve_candidate":
            args = ApproveCandidateInput(**arguments)
            result = _candidate_store().transition(
                args.candidate_id,
                expected_revision=args.expected_revision,
                target_state="approved",
                state_reason=args.approval_rationale,
            ).model_dump(mode="json")
        elif name == "block_candidate":
            args = CandidateReasonInput(**arguments)
            result = _candidate_store().transition(
                args.candidate_id, expected_revision=args.expected_revision,
                target_state="blocked", state_reason=args.rationale,
            ).model_dump(mode="json")
        elif name == "mark_candidate_not_warranted":
            args = CandidateReasonInput(**arguments)
            result = _candidate_store().transition(
                args.candidate_id, expected_revision=args.expected_revision,
                target_state="not-warranted", state_reason=args.rationale,
            ).model_dump(mode="json")
        elif name == "link_candidate_task":
            args = LinkCandidateTaskInput(**arguments)
            _task_store().get(args.task_id)
            result = _candidate_store().link_task(
                args.candidate_id, expected_revision=args.expected_revision, task_id=args.task_id
            ).model_dump(mode="json")
        elif name == "complete_candidate":
            args = CompleteCandidateInput(**arguments)
            if args.final_reference.kind == "managed-tool":
                _tool_registry().get(args.final_reference.id)
            result = _candidate_store().transition(
                args.candidate_id,
                expected_revision=args.expected_revision,
                target_state=args.outcome,
                state_reason=args.completion_rationale,
                final_reference=args.final_reference,
            ).model_dump(mode="json")
        elif name == "list_targets":
            EmptyInput(**arguments)
            result = {
                "targets": [
                    {
                        "id": target_id,
                        "display_name": target.display_name,
                        "transport": target.transport,
                        "capabilities": target.capabilities,
                        "enabled": target.enabled,
                        "max_timeout_seconds": _config.resolved_max_timeout(target),
                        "max_synchronous_timeout_seconds": _config.resolved_max_synchronous_timeout(target),
                        "max_output_bytes": _config.resolved_max_output(target),
                        "max_heavy_concurrency": target.max_heavy_concurrency,
                        "heavy_admission_enabled": target.heavy_command_wrapper is not None,
                    }
                    for target_id, target in sorted(_config.targets.items())
                ]
            }
        elif name == "list_scripts":
            EmptyInput(**arguments)
            result = {"scripts": [script.summary() for script in _tool_registry().list()]}
        elif name == "get_script":
            args = GetScriptInput(**arguments)
            result = _tool_registry().get(args.script_id).detail()
        elif name == "list_runs":
            args = ListRunsInput(**arguments)
            _run_store().cleanup()
            result = {
                "runs": [
                    record.summary()
                    for record in _run_store().list(
                        status=args.status,
                        task_id=args.task_id,
                        limit=args.limit,
                    )
                ]
            }
        elif name == "get_run":
            args = GetRunInput(**arguments)
            result = _run_store().get(args.run_id).model_dump()
        elif name == "await_run_terminal":
            args = AwaitRunTerminalInput(**arguments)
            result = await _await_terminal_execution(
                args.run_id, max_wait_seconds=args.max_wait_seconds
            )
        elif name == "set_run_retained":
            args = RetainRunInput(**arguments)
            result = _run_store().set_retained(args.run_id, args.retained).model_dump()
        elif name == "list_tasks":
            args = ListTasksInput(**arguments)
            _task_store().cleanup()
            result = {
                "tasks": [
                    record.summary()
                    for record in _task_store().list(
                        status=args.status,
                        include_archived=args.include_archived,
                        limit=args.limit,
                    )
                ]
            }
        elif name == "get_task":
            args = GetTaskInput(**arguments)
            result = _task_store().get(args.task_id).model_dump()
        elif name == "acquire_task_lease":
            args = AcquireTaskLeaseInput(**arguments)
            result = _task_store().acquire_execution_lease(
                args.task_id,
                executor_id=args.executor_id,
                scope=args.scope,
                lease_seconds=args.lease_seconds,
            )
        elif name == "refresh_task_lease":
            args = RefreshTaskLeaseInput(**arguments)
            result = _task_store().refresh_execution_lease(
                args.task_id,
                lease_id=args.lease_id,
                lease_seconds=args.lease_seconds,
            )
        elif name == "release_task_lease":
            args = ReleaseTaskLeaseInput(**arguments)
            result = _task_store().release_execution_lease(
                args.task_id,
                lease_id=args.lease_id,
            )
        elif name == "create_task":
            args = CreateTaskInput(**arguments)
            result = _task_store().create(
                title=args.title,
                objective=args.objective,
                project_ref=args.project_ref,
                next_action=args.next_action,
                continuity=args.continuity,
                retained=args.retained,
            ).model_dump()
        elif name == "update_task":
            args = UpdateTaskInput(**arguments)
            result = _task_store().update(
                args.task_id,
                expected_revision=args.expected_revision,
                title=args.title,
                objective=args.objective,
                project_ref=args.project_ref,
                clear_project_ref=args.clear_project_ref,
                status=args.status,
                next_action=args.next_action,
                clear_next_action=args.clear_next_action,
                continuity=args.continuity,
                reconcile_mutation=args.reconcile_mutation,
                retained=args.retained,
                task_lease_id=args.task_lease_id,
            ).model_dump()
        elif name == "close_task":
            args = CloseTaskInput(**arguments)
            result = _task_store().close(
                args.task_id,
                status=args.status,
                expected_revision=args.expected_revision,
                title=args.title,
                objective=args.objective,
                project_ref=args.project_ref,
                clear_project_ref=args.clear_project_ref,
                next_action=args.next_action,
                clear_next_action=args.clear_next_action,
                continuity=args.continuity,
                retained=args.retained,
                task_lease_id=args.task_lease_id,
            ).model_dump()
        elif name == "archive_task":
            args = ArchiveTaskInput(**arguments)
            result = _task_store().archive(args.task_id).model_dump()
        elif name in ("run_script", "run_readonly_script"):
            args = RunScriptInput(**arguments)
            script = _tool_registry().get(args.script_id)
            if name == "run_readonly_script" and (script.metadata.mutating or not script.metadata.idempotent):
                raise ValueError("read-only managed route requires mutating=false and idempotent=true")
            target, connect_timeout, max_output = _target_runtime(
                args.target, script.metadata.timeout_seconds
            )
            ensure_target_compatible(script, target.capabilities)
            run_id, execution = await _tracked_ssh_run(
                operation="run_script",
                target_id=args.target,
                target=target,
                remote_command=build_script_command(script, args.arguments),
                timeout_seconds=script.metadata.timeout_seconds,
                connect_timeout_seconds=connect_timeout,
                max_output_bytes=max_output,
                may_mutate=script.metadata.mutating,
                purpose=args.purpose,
                result_ref=args.result_ref,
                execution_class=args.execution_class,
                lease_root=_config.workspace.runs,
                idempotent=script.metadata.idempotent,
                task_id=args.task_id,
                task_lease_id=args.task_lease_id,
                stdin_text=script.content,
                script_id=script.metadata.id,
                script_source=script.source_id,
                script_sha256=script.sha256,
                argument_names=list(args.arguments),
            )
            result = {
                "run_id": run_id,
                "script_id": script.metadata.id,
                "source": script.source_id,
                "sha256": script.sha256,
                "mutating": script.metadata.mutating,
                "idempotent": script.metadata.idempotent,
                "execution": execution,
            }
        elif name in ("start_script", "start_readonly_script"):
            args = RunScriptInput(**arguments)
            script = _tool_registry().get(args.script_id)
            if name == "start_readonly_script" and (script.metadata.mutating or not script.metadata.idempotent):
                raise ValueError("read-only managed route requires mutating=false and idempotent=true")
            target, _, _ = _target_runtime(
                args.target, script.metadata.timeout_seconds, synchronous=False
            )
            ensure_target_compatible(script, target.capabilities)
            _prepare_task_execution(
                task_id=args.task_id,
                may_mutate=script.metadata.mutating,
                purpose=args.purpose,
                task_lease_id=args.task_lease_id,
            )
            result = await _submit_async_execution(
                ExecutionSubmission(
                    operation="run_script",
                    target=args.target,
                    remote_command=build_script_command(script, args.arguments),
                    stdin_text=script.content,
                    timeout_seconds=script.metadata.timeout_seconds,
                    purpose=args.purpose,
                    result_ref=args.result_ref,
                    execution_class=args.execution_class,
                    may_mutate=script.metadata.mutating,
                    idempotent=script.metadata.idempotent,
                    task_id=args.task_id,
                    script_id=script.metadata.id,
                    script_source=script.source_id,
                    script_sha256=script.sha256,
                    argument_names=list(args.arguments),
                ),
            )
        elif name == "cancel_run":
            args = CancelRunInput(**arguments)
            if not args.confirm:
                raise ValueError("cancel_run requires confirm=true")
            try:
                run_record = _run_store().get(args.run_id)
            except ValueError:
                run_record = None
            if run_record is not None and run_record.task_id is not None:
                _task_store().authorize_execution_lease(
                    run_record.task_id,
                    task_lease_id=args.task_lease_id,
                )
            result = await _cancel_async_execution(args.run_id)
        elif name == "start_command":
            args = CommandInput(**arguments)
            _target_runtime(args.target, args.timeout_seconds, synchronous=False)
            _prepare_task_execution(
                task_id=args.task_id,
                may_mutate=True,
                purpose=args.purpose,
                task_lease_id=args.task_lease_id,
            )
            result = await _submit_async_execution(
                ExecutionSubmission(
                    operation="run_command",
                    target=args.target,
                    remote_command=args.command,
                    timeout_seconds=args.timeout_seconds,
                    purpose=args.purpose,
                    result_ref=args.result_ref,
                    execution_class=args.execution_class,
                    may_mutate=True,
                    task_id=args.task_id,
                ),
            )
        elif name == "run_command":
            args = CommandInput(**arguments)
            target, connect_timeout, max_output = _target_runtime(
                args.target, args.timeout_seconds
            )
            run_id, execution = await _tracked_ssh_run(
                operation="run_command",
                target_id=args.target,
                target=target,
                remote_command=args.command,
                timeout_seconds=args.timeout_seconds,
                connect_timeout_seconds=connect_timeout,
                max_output_bytes=max_output,
                may_mutate=True,
                purpose=args.purpose,
                result_ref=args.result_ref,
                execution_class=args.execution_class,
                lease_root=_config.workspace.runs,
                task_id=args.task_id,
                task_lease_id=args.task_lease_id,
            )
            result = {"run_id": run_id, "execution": execution}
        elif name == "start_shell":
            args = ShellInput(**arguments)
            _target_runtime(args.target, args.timeout_seconds, synchronous=False)
            _prepare_task_execution(
                task_id=args.task_id,
                may_mutate=True,
                purpose=args.purpose,
                task_lease_id=args.task_lease_id,
            )
            result = await _submit_async_execution(
                ExecutionSubmission(
                    operation="run_shell",
                    target=args.target,
                    remote_command=f"{args.interpreter} -s --",
                    stdin_text=args.script,
                    timeout_seconds=args.timeout_seconds,
                    purpose=args.purpose,
                    result_ref=args.result_ref,
                    execution_class=args.execution_class,
                    may_mutate=True,
                    task_id=args.task_id,
                ),
            )
        elif name == "run_shell":
            args = ShellInput(**arguments)
            target, connect_timeout, max_output = _target_runtime(
                args.target, args.timeout_seconds
            )
            run_id, execution = await _tracked_ssh_run(
                operation="run_shell",
                target_id=args.target,
                target=target,
                remote_command=f"{args.interpreter} -s --",
                timeout_seconds=args.timeout_seconds,
                connect_timeout_seconds=connect_timeout,
                max_output_bytes=max_output,
                may_mutate=True,
                purpose=args.purpose,
                result_ref=args.result_ref,
                execution_class=args.execution_class,
                lease_root=_config.workspace.runs,
                task_id=args.task_id,
                task_lease_id=args.task_lease_id,
                stdin_text=args.script,
            )
            result = {"run_id": run_id, "execution": execution}
        else:
            raise ValueError(f"unknown tool: {name}")
    except ValidationError as exc:
        return [types.TextContent(type="text", text=f"ERROR: invalid tool input: {exc}")]
    except (ValueError, RuntimeError) as exc:
        return [types.TextContent(type="text", text=f"ERROR: {exc}")]
    except Exception:
        await app.request_context.session.send_log_message("error", traceback.format_exc())
        raise

    return [
        types.TextContent(
            type="text",
            text=json.dumps(result, ensure_ascii=False, separators=(",", ":")),
        )
    ]


def initialize_runtime(config: ReachConfig, *, executor_service: ExecutorService | None = None) -> None:
    global _config, _run_store_instance, _task_store_instance, _candidate_store_instance, _executor_service
    global _skill_registry_cache, _skill_registry_cache_at
    global _skill_registry_cache_config_signature, _skill_registry_cache_source_snapshot
    _config = config
    set_executor_service(executor_service)
    _skill_registry_cache = None
    _skill_registry_cache_at = 0.0
    _skill_registry_cache_config_signature = None
    _skill_registry_cache_source_snapshot = None
    # A passive peer must not expire unsent recovery records during startup.
    # It cleans only individually ACKed, retention-eligible records after sync.
    passive_sync = (
        _config.topology is not None
        and _config.topology.effective_mode == "passive"
        and _config.topology.primary_target is not None
    )
    _run_store_instance = RunStore(
        _config.workspace.runs,
        database=_config.workspace.database,
        completed_days=None if passive_sync else _config.retention.runs.completed_days,
        reconcile_modes={"sync"},
    )
    if not passive_sync:
        _run_store_instance.cleanup()
    _task_store_instance = TaskStore(
        _config.workspace.tasks,
        _config.workspace.trash,
        database=_config.workspace.database,
        archived_days=None if passive_sync else _config.retention.tasks.archived_days,
    )
    _task_store_instance.repair()
    if not passive_sync:
        _task_store_instance.cleanup()
    _candidate_store_instance = (
        CandidateStore(_config.workspace.candidates, database=_config.workspace.database)
        if _config.workspace.candidates is not None
        else None
    )


async def run_stdio() -> None:
    from mcp.server.stdio import stdio_server

    initialize_runtime(load_config())
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


def main() -> None:
    asyncio.run(run_stdio())
