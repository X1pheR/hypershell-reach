# Release Lifecycle

Hypershell Reach uses Semantic Versioning. While the project is on `0.x`, minor versions may contain intentional contract changes; patch versions should remain backward-compatible fixes.

## Release flow

1. Start from a clean `main` checkout that matches the remote branch.
2. Run `uv run --frozen --extra dev pytest` and `bash scripts/ci-browser.sh`, build the repository Dockerfile with the exact package version and Git revision, and require repository CI for the exact commit to pass. The browser acceptance entrypoint is the canonical topology: Hypershell Reach UI and Playwright run as sibling containers on an ephemeral Docker network and communicate by container DNS, without host-network or host-visible bind-mount assumptions:

   ```bash
   package_version=$(python -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
   revision=$(git rev-parse HEAD)
   created=$(date -u -d "@$(git show -s --format=%ct HEAD)" +%Y-%m-%dT%H:%M:%SZ)
   docker build \
     --build-arg "REACH_VERSION=${package_version}" \
     --build-arg "REACH_REVISION=${revision}" \
     --build-arg "REACH_CREATED=${created}" \
     -t hypershell-reach:release-candidate .
   ```

   Verify the resulting OCI labels identify Hypershell Reach and contain the same version and revision before accepting the image.
3. Update the package version in `pyproject.toml` as part of the reviewed release commit.
4. Review user-facing changes, configuration compatibility, tool IDs and documented migration notes.
5. Create an annotated Git tag named `vX.Y.Z`; the tag version must match `pyproject.toml`. Use the tag annotation as the concise release notes and include upgrade considerations when required.
6. Push only the accepted tag. The `Release` workflow validates the tag/version pair, reruns the exact-tag test suite, builds wheel and sdist with `SOURCE_DATE_EPOCH` fixed to the release commit timestamp, writes `SHA256SUMS`, publishes the versioned multi-architecture container image, and creates the GitHub release from that tag. The image is `ghcr.io/<owner>/<repository>:X.Y.Z` for `linux/amd64` and `linux/arm64`; the release includes `IMAGE.txt` with its digest, platforms and exact source revision.
7. Treat the published tag and release assets as immutable. If release contents need correction, create a new version instead of replacing an accepted artifact.
8. Deployments select and pin an exact reviewed release or commit.
9. Validate the deployed revision through the deployment's normal acceptance checks. When a release changes an MCP tool contract, do not accept the deployment until the deployed server schema, gateway-exposed schema and every maintained consumer surface that receives that tool all expose the expected contract. A server-side schema change alone is not sufficient evidence that an already-bound consumer refreshed its tool metadata.

## Publication boundary

Repository CI validates source commits. The tag-triggered `Release` workflow validates and publishes accepted GitHub releases. Production deployment remains a separate operator action. The workflow publishes versioned container images to GHCR and records their digest in the immutable GitHub release. It does not publish to a Python package registry. Operators verify the selected image against `IMAGE.txt` and its version/revision labels before deployment; a release does not automatically replace a running peer. Reach peer replacement must be executed from an independent recovery path, never by the peer being replaced.

## Version 0.14.0 explicit Task hold

Adds the nonterminal `on-hold` Task state. Upgrade both peers and refresh MCP consumers before writing held records. Older releases cannot read held records; do not in-place downgrade while any exist. Preserve existing Task identity, evidence and pending mutation markers; deliberate resume restores execution eligibility. See [Runs and Tasks](runs-and-tasks.md).

## Version 0.13.3 MCP context efficiency

Successful MCP results now use compact, lossless JSON. The skill catalog accepts an optional stateless query over existing metadata; unfiltered requests preserve the full catalog and existing fields. Filtered results expose match and total counts with the unchanged revision. Consumers must refresh their tool schema to use the new optional argument.

## Version 0.13.1 Hermes snapshot validation correction

Fix the nonblocking `reach validate` reporter crash for `HermesSkillState(mode="snapshot")`, where `target=None` is intentionally allowed and no network lookup is required. CLI validation now reports a local snapshot and leaves remote Hermes source behavior, Task/Run peer protocols and deployment interfaces unchanged. Existing native peer configuration remains compatible with v0.13.0.

## Version 0.13.0 native peer metadata failback

Introduce optional active/passive topology and bounded one-way OCI→Home Task/Run
metadata convergence with source Task fencing, idempotent receipts, origin-qualified
read-only mirrors and `transferred` Task schema v3. This minor release requires
a **compatible version on both peers** before activating a passive sender.

The first passive start writes a durable one-time baseline marking existing open
OCI Tasks as read-only legacy history pending separate reconciliation. Configure
`mode: passive` **without** `primary_target` for the first rollout; only a later
reviewed change enabling the existing SSH target starts periodic transfer.
There is no support for in-place downgrade of transferred Task state to v0.12.1;
use matching pre-upgrade application+database backups for initial rollback.
No Candidate replication, automatic process replay or public peer writer exists.

## Version 0.12.1 Hermes content-only Skill detail parity

Fix the Web UI's Hermes Skill detail route to use the same content-only eligibility as the existing inventory; an unresolved effective state is not an absent Skill. MCP Skill discovery remains governed by the full effective Hermes registry, with no change to lifecycle authority or read-only file path restrictions. Add a Hermes snapshot-backed regression for list-to-detail parity after v0.12.0 was observed returning 404 on a live, listed Hermes Skill.

## Version 0.12 Skill browser details and deeplinks

The Skills list now links each active source-qualified ID to `/skills/<encoded-skill-id>`; the exact complete Markdown and package-local supporting files can be read from authenticated read-only UI routes. Pinned Mermaid 12.0.0/DOMPurify 3.4.16 distributions are served locally only on Skill pages, alongside the established markdown-it-py renderer, maintained task-list support and Pygments. New routes are additive and do not change MCP Skill contracts, Hermes activation/lifecycle, or Task/Run/Tool paths. Accept release only with exact-source regressions and browser verification of diagrams, relative links and security headers.

## Version 0.12 managed read-only tool routes

This minor release adds `run_readonly_script` and `start_readonly_script` as explicitly read-only MCP surfaces. Both require a registered, reviewed script whose metadata is `mutating=false` and `idempotent=true`; unsafe or unknown script metadata is rejected before execution. The existing generic `run_script` and `start_script` routes remain compatible and conservatively marked as potentially destructive. Bundled `git.summary-bounded` now has a 75-second timeout below the standard synchronous ceiling. No storage migration or service configuration change is required. After deployment, refresh gateway and client MCP tool metadata and prove the new route and its refusal of a mutating script before accepting consumer parity. A new route does not bypass a client safety refusal.

## Version 0.11 persistence upgrade

This minor feature release adds opt-in schema-v2 unified persistence. Follow [Unified persistence](unified-persistence.md) for the offline copy/validate/switch migration from v0.10, current-state rollback export, writable local directory and WAL backup requirements. Keep each peer independent, preserve Home-only Candidate authority in private deployments, and retain old stores until accepted retirement. Cancelled Tasks now also require explicit reconciliation of pending mutations. No visual redesign or new browser writer is included.

## Unreleased — native passive-to-primary failback candidate

The next minor release adds optional `topology.mode: active|passive` and a passive `primary_target` reference to an existing authenticated SSH target. It introduces origin-qualified, bounded, ACKed Task/Run metadata convergence and a narrow CLI importer, with a two-phase Task fence/promotion/transfer lifecycle. The primary remains the only ordinary execution owner. A fixed remote SSH importer command is deployment-owned; no public browser write API or general remote shell handler is added.

Activation requires: exact source/CI/browser acceptance, a compatibility-qualified image on **both** peers, a deployment-owned SSH import entrypoint with explicit node admission, first-start baseline quarantine of pre-existing OCI Tasks, independent OCI recovery, safe initial source/runtime state inventory and accepted pre-upgrade backups with a coherent restoration procedure. `transferred` records use Task schema v3 and must not be downgraded in place to v0.12.1. Do not publish or deploy a mixed peer pair without a reviewed release and backup/recovery plan.
