# Tool contracts

Hypershell Reach exposes raw bounded execution and registry-backed managed tools. Managed tools are the preferred surface for repeatable homelab operations. Sources can be package-bundled or deployment-owned filesystem directories.

Successful MCP tool results carry compact JSON in text content. JSON fields and values are unchanged; consumers must parse JSON rather than depend on presentation whitespace. Error text and output bounds are unchanged.

`skills_catalog` accepts an optional `query` (1–256 characters). All whitespace-separated terms must match case-insensitively across active skill metadata. Omit it for the complete catalog; filtered results include the matching `count`, unfiltered `total_count`, and the same catalog revision. A blank query is invalid. No skill is removed from the registry.

## Managed tool flow

```mermaid
flowchart LR
    Caller[Caller] --> ID[script_id + target + arguments]
    ID --> Registry[Configured tool sources]
    Registry --> Contract[Validate metadata and arguments]
    Contract --> Capability[Check target capabilities]
    Capability --> SSH[Bounded SSH execution]
```

The caller cannot select a source path, interpreter, raw argv or environment variables.

## `list_scripts`

Returns compact metadata for all registered scripts. Tool sources are rescanned on each registry call, so source changes do not require a registry database or manual synchronization.

Duplicate script IDs are rejected. They do not use source precedence.

## `get_script`

Returns one script's metadata, source ID, relative path, content hash, size, timeout and typed argument contract. Source code is not returned.

## Read-only managed script execution

Use `run_readonly_script` for a registered script whose contract is both `mutating: false` and `idempotent: true`. Use `start_readonly_script` when its fixed timeout exceeds the synchronous limit or the inspection may take longer than the request transport can sustain. Both routes expose MCP `readOnlyHint=true`, `destructiveHint=false` and `idempotentHint=true`. They retain `openWorldHint=true` because a read-only registered script may inspect external services.

The server rechecks the current registry metadata before dispatch and rejects any script that is mutating or not idempotent. These annotations describe the enforced interface, not a platform approval or a guarantee about untrusted tool-source content. Existing source review, user authorization and all client safeguards continue to apply. The named script's typed arguments, source bytes, provenance and target-capability check remain unchanged. The two routes cannot run caller-authored shell input or arbitrary executables. The asynchronous variant creates the usual Reach Run evidence; execution metadata still records `may_mutate=false`.

Mutating scripts, or scripts that do not qualify for the read-only contract, remain on the existing `run_script` / `start_script` interfaces with their deliberately conservative MCP safety annotations. Do not relabel those generic surfaces as read-only. A client safety refusal still ends the refused operation; the read-only route is for independently legitimate inspection, not an alternate path to a previously denied effect.

## `run_script`

Inputs:

- `script_id`
- `target`
- `purpose`
- `arguments`

The server resolves the exact registered script, validates arguments, checks required target capabilities and sends the script content over SSH stdin. The target does not need a repository checkout. `purpose` is required and describes why the execution exists; it is not a place for script content, argument values, environment values or secrets.

The script-owned `timeout_seconds` cannot exceed the configured target maximum. For synchronous `run_script`, it also cannot exceed the target's effective synchronous transport-safe maximum; longer managed work uses `start_script`. Scripts are never retried automatically.

Arguments become deterministic `--kebab-name value` pairs in metadata order. `string_list` values repeat the same flag once per item, preserving list order. String values are shell-quoted by Hypershell Reach before the remote interpreter is invoked. The caller cannot supply raw argv.

## Script frontmatter

Managed scripts use YAML frontmatter stored as comments at the start of a `.sh` or `.py` file. A shebang may appear before the opening marker.

```bash
#!/usr/bin/env bash
# ---
# id: system.echo
# name: Echo
# description: Echo one bounded message.
# domain: system
# interpreter: bash
# requires: [linux]
# mutating: false
# idempotent: true
# timeout_seconds: 15
# arguments:
#   - name: message
#     type: string
#     required: true
#     max_length: 256
# ---
```

Required metadata:

| Field | Meaning |
| --- | --- |
| `id` | Global tool ID. Must start with `<domain>.`. |
| `name` | Short display name. |
| `description` | Technical purpose. |
| `domain` | Stable functional domain. |
| `interpreter` | `sh`, `bash` or `python3`. |
| `requires` | Additional target capabilities. |
| `mutating` | Whether normal execution can change state. |
| `idempotent` | Whether repeating the same operation is intended to be safe. |
| `timeout_seconds` | Fixed execution timeout for the managed script. |
| `arguments` | Ordered typed argument definitions. |

The interpreter adds its own required capability automatically. A Bash script therefore requires `bash` even when `requires` only lists `linux`.

### Arguments

Supported v1 types are `string`, `string_list`, `integer`, `number` and `boolean`.

String and `string_list` items may define `enum`, `pattern`, `min_length` and `max_length`. A `string_list` may additionally define `min_items` and `max_items`; absent bounds default to 1 and 64. Hypershell Reach serializes each item as a repeated flag rather than flattening the list into one string. Integer arguments may define `minimum` and `maximum`. Optional arguments are omitted from argv when absent. Unknown arguments fail validation.

Strings and list items without an explicit `max_length` are limited to 4096 characters.

### Bounded numeric arguments

The additive `number` type supports fractional quantities without changing existing argument types.

- **NUM-001:** A number accepts JSON integers and floats and produces one deterministic, round-trippable decimal argv value in metadata order. It never coerces a string or boolean.
- **NUM-002:** Both `minimum` and `maximum` are required for number metadata, must be finite JSON numbers, and define an inclusive ordered interval. Non-finite values and out-of-range arguments fail before dispatch.
- **NUM-003:** Existing string, string-list, integer and boolean validation, metadata compatibility, omitted-option behavior and unknown-argument rejection remain unchanged.
- **NUM-004:** Registry detail exposes the exact type and numeric bounds. Sync and async managed execution use the same validator; no new execution, credential or persistence authority is introduced.

Deploy a release supporting `number` before registering number-typed scripts. Remove those scripts before rolling back to an older Reach release. Existing scripts require no migration.


## Source safety

Discovery is recursive but does not traverse common VCS, dependency or cache directories. Managed script files and discovered subdirectories must not be symlinks. Scripts larger than 256 KiB and frontmatter larger than 16 KiB are rejected.

Files without Hypershell Reach frontmatter are ignored.

## Bundled tools

Bundled tools are versioned with the Hypershell Reach package and enabled only when configuration includes a `type: bundled` tool source.

### `performance.host-preflight`

Performs a read-only Linux host-load admission check before representative performance measurements. It samples aggregate CPU and normalized one-minute load and can include bounded `docker stats` CPU diagnostics when Docker is available or required.

The default gates match the migrated Agent Tooling contract: 50% aggregate CPU, 75% one-minute load per logical CPU and 25% for any reported container. `interval_ms` replaces the legacy free-form fractional-seconds argument so the Hypershell Reach v1 contract remains integer-typed and bounded. The tool writes no result file; Hypershell Reach Run state owns execution metadata.

Exit `0` means the measurement window is ready, `1` means the window is busy and `2` means a required local metric boundary failed.

### `git.summary-bounded`

Produces a bounded read-only Git work-tree summary. It uses a temporary `HOME`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_OPTIONAL_LOCKS=0` and a command-scoped `safe.directory` override, preserving the isolation contract migrated from Agent Tooling without its shared shell-library dependency.

The caller supplies an absolute repository path and may bound status and `diff --check` diagnostics or require a clean work tree. Its fixed 75-second timeout is below the standard synchronous target ceiling, so the read-only route can run it without an unnecessary asynchronous transport on the standard profile. The result includes branch/HEAD/upstream state, ahead/behind counts, staged/unstaged/untracked/conflict counts, bounded status and diagnostics, and compact-stat line counts. The tool writes no result file; MCP output and Hypershell Reach Run state own transport and execution metadata.

Exit `0` means the requested Git policy passed, `1` means the repository is dirty when cleanliness was required or `diff --check` failed, and `2` means preflight or local Git execution failed.

### `filesystem.snapshot-modes`

Writes the existing `agent-tooling-file-modes-v1` tab-separated mode/type contract for one to 256 explicit absolute paths. The target paths themselves are never modified, but creating or replacing the snapshot file is a mutation, so this tool is intentionally separate from comparison and is recorded by Hypershell Reach with `mutating=true` and `idempotent=false`. Existing snapshots are refused unless `force=true` is explicitly supplied.

### `filesystem.compare-modes`

Reads an `agent-tooling-file-modes-v1` snapshot and compares up to 256 entries against current mode/type state without mutation. Legacy v1 snapshots remain compatible. Exit `0` means every entry matches, `1` means one or more mode/type mismatches were detected, and `2` means the snapshot contract or local read boundary is invalid.

Unlike the legacy helper, comparison returns JSON only through stdout; Hypershell Reach owns output transport and Run metadata, so a second `--json-output` write path is unnecessary.

### `filesystem.literal-match-count`

Counts an exact byte sequence from one bounded needle file inside another bounded file and asserts the expected count. It is intended for pre-change anchor checks where textual normalization would be unsafe. Both paths must be absolute; the target is capped at 16 MiB and the needle at 1 MiB. Empty needles are rejected.

Exit `0` means the exact count matched, `1` means the observed count differed and `2` means the local file contract was invalid. The tool is read-only and replaces the literal match-count mode from the legacy Compose preflight without coupling that generic filesystem check to Docker Compose.

## Task tools

### `list_tasks` / `get_task`

Read active or archived Task continuity records. Task v1 YAML remains readable without an implicit rewrite. Task v2 records expose a monotonic `revision`; compact listings include both `schema_version` and `revision`.

### Task execution leases

`acquire_task_lease` establishes one bounded exclusive executor for an open Task and returns an opaque `tlease-...` lease ID plus the active owner state. A second executor receives `acquired=false` and the current `executor_id`, `scope` and expiry instead of taking ownership. `refresh_task_lease` extends only the matching lease. `release_task_lease` performs explicit handoff. Lease metadata is stored separately from `task.yaml`, so acquire/refresh/release do not increment the Task revision or rewrite continuity state.

While a lease is active, Task-linked mutating execution, `update_task`, `close_task`, and cancellation of a locally known Task-owned asynchronous Run require the matching `task_lease_id`. Read-only Task-linked execution remains available without the token. Lease expiry removes only execution ownership: it never clears `[reach:pending-mutation]`, never reconciles postconditions and never authorizes replay of ambiguous work. Tasks without an active lease retain the pre-lease compatibility behavior.

### `create_task`

Creates a Task v2 record at revision `1` in the configured active Task root. A Task record contains logical continuity state only: it does not persist its filesystem path, an evidence path, secrets, or Run backlinks. New Tasks do not create an `evidence/` directory.

### `update_task`

Applies a typed partial update to one Task. When an execution lease is active, the caller must supply its matching `task_lease_id`. `continuity` is merge-patched: fields omitted from the request keep their committed values, while explicitly supplied fields replace that field; use an explicit empty list to clear a list field. Callers that perform read-modify-write flows should supply `expected_revision`; a stale value is rejected before state is committed. The argument remains optional for compatibility with the pre-v2 MCP contract, while all writes are serialized by a per-Task interprocess lock.

When a Task-linked Reach execution is potentially mutating, Reach writes one reserved `[reach:pending-mutation]` blocker before dispatch/submission. `update_task(reconcile_mutation=...)` is the explicit evidence-bearing release path: it removes only the generated mutation blocker and appends the supplied postcondition evidence to `continuity.validation`. A continuity patch cannot silently remove that generated blocker. A terminal `status` routes through the same server-owned close boundary as `close_task`, so reconciliation must occur before terminal close.

### `close_task`

Closes one Task as `completed` or `cancelled`. When an execution lease is active, the matching `task_lease_id` is required; committed closure removes lease metadata. The server owns the complete boundary: final Task validation, revision increment, durable YAML replacement, Task-directory move to the archive root, and required directory fsyncs. A new `completed` close fails closed while `next_action` is still set or any continuity blocker remains, including the generated pending-mutation blocker. `cancelled` remains available for abandoned work that intentionally ends with unresolved state. Retrying the same committed final state is idempotent, including recovery when the final record or archive rename committed before the caller received success.

### `archive_task`

Backward-compatible terminal archival helper. It remains idempotent for callers using the previous two-step contract, but new callers should use `close_task` or a terminal `update_task`. Open Tasks cannot be archived.

## Candidate tools

### `tooling_candidates`

Backward-compatible read-only view of explicit candidates from the optional legacy Markdown tooling registry. Its result shape is retained for existing consumers.

### `preview_candidate_imports`

Read-only compatibility adapter from `tooling-registry-v1` to incomplete `candidate-v1` drafts. It copies only explicit legacy fields, reports missing required Candidate fields, and never mutates state.

### `list_candidates` / `get_candidate`

Read Hypershell Reach-owned Candidate YAML state when `workspace.candidates` is configured. `list_candidates` may filter by the six-state Candidate lifecycle.

### `create_candidate`

When `candidate_id` is omitted, Reach allocates a collision-safe `CAN-<32 hex>` ID server-side. Explicit IDs remain supported for controlled migration and operator-authored records.

Creates revision `1` with state `candidate`. The first observed opportunity has `problem.recurrence_count=1` by default. Required proposal content includes problem/cause/evidence, capability, typed input/output descriptions, safety boundary, acceptance postconditions, ownership and promotion rationale. The optional legacy free-text `problem.recurrence` remains readable for existing Candidate v1 records but is not required for new intake. There is no arbitrary document mutation API.

### `update_candidate`

Updates proposal content only and requires `expected_revision`. Generic content updates must preserve `problem.recurrence_count`; only `record_candidate_occurrence` may increment it. Lifecycle state is deliberately absent from this input contract, so approval cannot be smuggled through a generic update.

### `record_candidate_occurrence`

Records exactly one later distinct observed occurrence of the same underlying gap by atomically incrementing `problem.recurrence_count` and the Candidate revision. It requires `expected_revision`, is intentionally non-idempotent, changes no proposal/lifecycle fields and does not authorize implementation. Re-reviewing or retrying the same incident is not another occurrence; callers must not invoke it merely because closure or analysis ran again.

### `approve_candidate`

Transitions an eligible Candidate to `approved` with `expected_revision` and an approval rationale. Callers may invoke it only after explicit operator authorization. Hypershell Reach validates state mechanics; availability of this tool is not authorization.

### `block_candidate` / `mark_candidate_not_warranted`

Typed state transitions that require `expected_revision` and preserve the original promotion rationale alongside the transition rationale.

### `link_candidate_task`

Links an approved or subsequently blocked Candidate to an existing Hypershell Reach Task using the Task ID. The Candidate stores no Task filesystem path.

### `complete_candidate`

Transitions an approved Candidate to `implemented` or `automated` and requires a final `managed-tool` or `capability` reference. A `managed-tool` reference must resolve in the current effective ToolRegistry before state is committed.

## Execution lifetime

Hypershell Reach intentionally exposes two execution lifetimes. `run_command`, `run_shell` and `run_script` are synchronous and may run only up to the target's effective `max_synchronous_timeout_seconds`. `start_command`, `start_shell` and `start_script` submit durable asynchronous work to the separately supervised executor and return a Run ID immediately; they may use the full effective `max_timeout_seconds`. The split is explicit rather than automatically changing a tool's return shape based on duration.

Accepted asynchronous work is owned by the executor, not by the requesting MCP connection. Use `await_run_terminal` for one bounded server-side observation window when the caller needs terminal state without client-side polling; `get_run` and `list_runs` remain immediate state reads. None of these observation tools can duplicate execution. Caller disconnect is not cancellation.

### `run_command` / `start_command`

Both execute one non-interactive command on one configured target. A Task-linked mutating call must also supply the matching active `task_lease_id` when that Task is leased. `purpose` is required and must explain why the execution exists without copying command text, argument values, environment values or secrets into persisted state. `run_command` returns the bounded execution result synchronously; `start_command` returns durable acceptance and a Run ID. Commands are never retried automatically.

### `run_shell` / `start_shell`

Both execute bounded `sh` or `bash` input over SSH stdin. `purpose` is required and must explain why the execution exists without copying command text, shell/script bodies, argument values, environment values or secrets into persisted state. Use raw shell execution only when a managed tool does not yet exist and the caller is authorized to use it.

### `run_script` / `start_script`

Both preserve the same registry-owned script content, typed arguments, capability checks, fixed script timeout, mutation classification, idempotency metadata, source ID and content hash. `start_script` changes execution lifetime only; it does not weaken the managed-tool contract.

### `await_run_terminal`

Waits for one existing Run for a caller-selected bounded window of 0 to 90 seconds and returns only `run_id`, status, terminal state, the bounded persisted `result_summary`, and reconciliation metadata. It never submits, replays or cancels remote work. When the live executor has authoritative evidence that an asynchronous `running` record no longer has an owned execution task, Reach reconciles that stale bookkeeping state once as `unknown` with `ExecutorOwnershipLost`. Without authoritative owner evidence, a still-running Run remains `running`.

### `cancel_run`

Cancels one running asynchronous Run through its owning executor and requires `confirm=true`. If the persisted Run is linked to a Task with an active execution lease, the matching `task_lease_id` is also required. Cancellation is idempotent for an already terminal Run and never starts or retries execution. A normal MCP disconnect does not imply cancellation.

For all six execution tools, purpose is normalized by trimming outer whitespace and must then contain 1 to 512 printable characters on one line. Historical Run v1 records can still be returned by `list_runs` and `get_run`; they expose `purpose: null` and `result_summary: null`. New Run v3 records add `execution_mode: sync|async` while preserving the bounded server-generated result summary introduced in v2. See [Runs and tasks](runs-and-tasks.md) for the persisted safety and compatibility contract.
