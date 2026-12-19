from __future__ import annotations

import json

import pytest

from hypershell_reach import server
from hypershell_reach.config import ReachConfig
from hypershell_reach.hermes_snapshot import build_snapshot_payload
from hypershell_reach.skills import HermesState, skill_source_content_fingerprint


def _config(tmp_path) -> ReachConfig:
    skill_dir = tmp_path / "skills/example"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: example\ndescription: Example skill.\n---\n# Example\n\nInstructions.\n",
        encoding="utf-8",
    )
    return ReachConfig.model_validate(
        {
            "schema_version": 1,
            "workspace": {
                "tmp": str(tmp_path / "tmp"),
                "runs": str(tmp_path / "runs"),
                "tasks": str(tmp_path / "tasks"),
                "trash": str(tmp_path / "trash"),
            },
            "sources": {
                "skills": [
                    {
                        "id": "hermes",
                        "type": "hermes",
                        "path": str(tmp_path / "skills"),
                        "os_platform": "linux",
                        "state": {
                            "target": "hermes",
                            "python_executable": "/usr/bin/python3",
                            "config_path": "/tmp/config.yaml",
                            "repo_path": "/tmp/hermes",
                            "consumer_platform": "cli",
                        },
                    }
                ]
            },
            "targets": {
                "hermes": {
                    "display_name": "Hermes",
                    "capabilities": ["linux", "python3"],
                    "ssh": {
                        "host": "203.0.113.10",
                        "user": "operator",
                        "identity_file": "/run/key",
                        "known_hosts_file": "/run/known_hosts",
                    },
                }
            },
        }
    )


@pytest.mark.asyncio
async def test_catalog_uses_local_hermes_state_snapshot_without_ssh(tmp_path, monkeypatch) -> None:
    payload = _config(tmp_path).model_dump(mode="json")
    snapshot_path = tmp_path / "hermes-state.json"
    payload["sources"]["skills"][0]["state"] = {
        "mode": "snapshot",
        "snapshot_path": str(snapshot_path),
    }
    config = ReachConfig.model_validate(payload)
    source = config.sources.skills[0]
    snapshot_path.write_text(
        json.dumps(
            build_snapshot_payload(
                source_id=source.id,
                state=HermesState(
                    effective_names=frozenset({"example"}),
                    disabled=frozenset(),
                    external_dirs=(),
                    consumer_platform="cli",
                ),
                content_fingerprint=skill_source_content_fingerprint(source),
            ),
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(server, "_config", config, raising=False)

    async def fail_run_ssh(**kwargs):
        raise AssertionError(f"snapshot-backed catalog attempted SSH: {kwargs}")

    monkeypatch.setattr(server, "run_ssh", fail_run_ssh)
    catalog_content = await server.call_tool("skills_catalog", {"refresh": True})
    catalog = json.loads(catalog_content[0].text)

    # MCP text carries JSON data, not presentation whitespace.
    assert catalog_content[0].text == json.dumps(
        catalog, ensure_ascii=False, separators=(",", ":")
    )
    assert catalog["count"] == 1
    assert catalog["skills"][0]["id"] == "hermes:example"

    matched = json.loads((await server.call_tool("skills_catalog", {"query": "EXAMPLE skill"}))[0].text)
    assert matched["skills"] == catalog["skills"]
    assert matched["count"] == 1
    assert matched["total_count"] == 1
    assert matched["catalog_revision"] == catalog["catalog_revision"]

    unmatched = json.loads((await server.call_tool("skills_catalog", {"query": "nonexistent"}))[0].text)
    assert unmatched["skills"] == []
    assert unmatched["count"] == 0
    assert unmatched["total_count"] == 1
    assert unmatched["catalog_revision"] == catalog["catalog_revision"]

    blank = await server.call_tool("skills_catalog", {"query": " "})
    assert blank[0].text.startswith("ERROR:")


@pytest.mark.asyncio
async def test_snapshot_state_change_invalidates_skill_cache(tmp_path, monkeypatch) -> None:
    payload = _config(tmp_path).model_dump(mode="json")
    snapshot_path = tmp_path / "hermes-state.json"

    payload["sources"]["skills"][0]["state"] = {
        "mode": "snapshot",
        "snapshot_path": str(snapshot_path),
    }
    config = ReachConfig.model_validate(payload)
    source = config.sources.skills[0]

    def write_snapshot(*, effective_names: list[str], disabled: list[str]) -> None:
        snapshot_path.write_text(
            json.dumps(
                build_snapshot_payload(
                    source_id=source.id,
                    state=HermesState(
                        effective_names=frozenset(effective_names),
                        disabled=frozenset(disabled),
                        external_dirs=(),
                        consumer_platform="cli",
                    ),
                    content_fingerprint=skill_source_content_fingerprint(source),
                ),
                sort_keys=True,
            ),
            encoding="utf-8",
        )

    write_snapshot(effective_names=["example"], disabled=[])
    monkeypatch.setattr(server, "_config", config, raising=False)

    first_content = await server.call_tool("skills_catalog", {"refresh": True})
    first = json.loads(first_content[0].text)
    assert first["count"] == 1

    write_snapshot(effective_names=[], disabled=["example"])
    second_content = await server.call_tool("skills_catalog", {})
    second = json.loads(second_content[0].text)

    assert second["count"] == 0


@pytest.mark.asyncio
async def test_snapshot_catalog_rejects_content_mismatch(tmp_path, monkeypatch) -> None:
    payload = _config(tmp_path).model_dump(mode="json")
    snapshot_path = tmp_path / "hermes-state.json"
    payload["sources"]["skills"][0]["state"] = {
        "mode": "snapshot",
        "snapshot_path": str(snapshot_path),
    }
    config = ReachConfig.model_validate(payload)
    source = config.sources.skills[0]
    snapshot_path.write_text(
        json.dumps(
            build_snapshot_payload(
                source_id=source.id,
                state=HermesState(
                    effective_names=frozenset({"example"}),
                    disabled=frozenset(),
                    external_dirs=(),
                    consumer_platform="cli",
                ),
                content_fingerprint=skill_source_content_fingerprint(source),
            ),
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    skill_path = tmp_path / "skills/example/SKILL.md"
    skill_path.write_text(skill_path.read_text(encoding="utf-8") + "\nchanged after snapshot\n", encoding="utf-8")
    monkeypatch.setattr(server, "_config", config, raising=False)

    content = await server.call_tool("skills_catalog", {"refresh": True})

    assert content[0].text.startswith("ERROR: Hermes snapshot content fingerprint mismatch")


@pytest.mark.asyncio
async def test_catalog_and_get_use_live_hermes_state(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setattr(server, "_config", config, raising=False)
    calls = 0

    async def fake_run_ssh(**kwargs):
        nonlocal calls
        calls += 1
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    catalog_content = await server.call_tool("skills_catalog", {})
    catalog = json.loads(catalog_content[0].text)
    detail_content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})
    detail = json.loads(detail_content[0].text)

    assert catalog["skills"] == [
        {
            "id": "hermes:example",
            "name": "example",
            "description": "Example skill.",
            "category": None,
        }
    ]
    assert catalog["categories"] == []
    assert catalog["count"] == 1
    assert len(catalog["catalog_revision"]) == 64
    assert "Reuse this catalog" in catalog["hint"]
    assert detail["skill_md"]["content"].startswith("---")
    assert calls == 1

    refreshed_content = await server.call_tool("skill_get", {"skill_id": "hermes:example", "refresh": True})
    refreshed = json.loads(refreshed_content[0].text)
    assert refreshed["name"] == "example"
    assert calls == 2


@pytest.mark.asyncio
async def test_disabled_skill_cannot_be_loaded(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setattr(server, "_config", config, raising=False)

    async def fake_run_ssh(**kwargs):
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": ["example"],
                        "external_dirs": [],
                        "effective_names": [],
                    }
                ),
                "bytes": 100,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})

    assert content[0].text == "ERROR: skill is not active: hermes:example"


@pytest.mark.asyncio
async def test_skill_get_default_reads_full_supported_skill(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    skill_path = tmp_path / "skills/example/SKILL.md"
    skill_path.write_text(
        "---\nname: example\ndescription: Example skill.\n---\n# Example\n\n" + ("x" * 40_000) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(server, "_config", config, raising=False)

    async def fake_run_ssh(**kwargs):
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})
    detail = json.loads(content[0].text)

    assert detail["skill_md"]["truncated"] is False
    assert detail["skill_md"]["total_bytes"] > 32_768


@pytest.mark.asyncio
async def test_skill_content_change_invalidates_cache_before_ttl(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setattr(server, "_config", config, raising=False)
    calls = 0

    async def fake_run_ssh(**kwargs):
        nonlocal calls
        calls += 1
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    first_content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})
    first = json.loads(first_content[0].text)
    skill_path = tmp_path / "skills/example/SKILL.md"
    skill_path.write_text(
        "---\nname: example\ndescription: Example skill.\n---\n# Example\n\nChanged instructions.\n",
        encoding="utf-8",
    )

    second_content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})
    second = json.loads(second_content[0].text)

    assert second["sha256"] != first["sha256"]
    assert calls == 2


@pytest.mark.asyncio
async def test_support_file_change_invalidates_cache_before_ttl(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    support = tmp_path / "skills/example/references/context.txt"
    support.parent.mkdir(parents=True)
    support.write_text("first", encoding="utf-8")
    monkeypatch.setattr(server, "_config", config, raising=False)
    calls = 0

    async def fake_run_ssh(**kwargs):
        nonlocal calls
        calls += 1
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    first_content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})
    first = json.loads(first_content[0].text)
    support.write_text("other", encoding="utf-8")
    second_content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})
    second = json.loads(second_content[0].text)

    assert second["sha256"] == first["sha256"]
    assert calls == 2


@pytest.mark.asyncio
async def test_configured_source_change_invalidates_cache_before_ttl(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setattr(server, "_config", config, raising=False)
    calls = 0

    async def fake_run_ssh(**kwargs):
        nonlocal calls
        calls += 1
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    await server.call_tool("skills_catalog", {})
    config.sources.skills[0].active_environments.append("docker")
    await server.call_tool("skills_catalog", {})

    assert calls == 2


@pytest.mark.asyncio
async def test_ttl_remains_fallback_for_unchanged_source(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    monkeypatch.setattr(server, "_config", config, raising=False)
    calls = 0

    async def fake_run_ssh(**kwargs):
        nonlocal calls
        calls += 1
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    snapshot_calls = 0
    original_snapshot = server.skill_sources_snapshot

    def counted_snapshot(sources):
        nonlocal snapshot_calls
        snapshot_calls += 1
        return original_snapshot(sources)

    monkeypatch.setattr(server, "skill_sources_snapshot", counted_snapshot)
    await server.call_tool("skills_catalog", {})
    await server.call_tool("skills_catalog", {})
    assert calls == 1
    assert snapshot_calls == 1

    server._skill_registry_cache_at -= server.SKILL_REGISTRY_CACHE_TTL_SECONDS + 1
    await server.call_tool("skills_catalog", {})

    assert calls == 2
    assert snapshot_calls == 2


@pytest.mark.asyncio
async def test_progressive_disclosure_does_not_auto_load_support_content(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)
    support = tmp_path / "skills/example/references/context.txt"
    support.parent.mkdir(parents=True)
    support.write_text("support-content-only", encoding="utf-8")
    monkeypatch.setattr(server, "_config", config, raising=False)

    async def fake_run_ssh(**kwargs):
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)
    detail_content = await server.call_tool("skill_get", {"skill_id": "hermes:example"})
    detail = json.loads(detail_content[0].text)

    assert {file["path"] for file in detail["files"]} == {"SKILL.md", "references/context.txt"}
    assert "support-content-only" not in detail_content[0].text

    support_content = await server.call_tool(
        "skill_read_file",
        {"skill_id": "hermes:example", "relative_path": "references/context.txt"},
    )
    support_result = json.loads(support_content[0].text)
    assert support_result["content"] == "support-content-only"


def test_skill_inputs_store_no_client_scope_or_loaded_skill_state() -> None:
    assert set(server.SkillCatalogInput.model_fields) == {"refresh", "query"}
    assert set(server.SkillGetInput.model_fields) == {"skill_id", "max_bytes", "refresh"}
    assert set(server.SkillReadFileInput.model_fields) == {
        "skill_id",
        "relative_path",
        "offset",
        "max_bytes",
        "refresh",
    }
    assert not any("loaded_skill" in name or "session_skill" in name for name in vars(server))


@pytest.mark.asyncio
async def test_export_hermes_snapshot_binds_live_state_to_content_without_runtime_store_mutation(tmp_path, monkeypatch) -> None:
    config = _config(tmp_path)

    async def fake_run_ssh(**kwargs):
        return {
            "status": "succeeded",
            "stdout": {
                "text": json.dumps(
                    {
                        "schema_version": 1,
                        "consumer_platform": "cli",
                        "disabled": [],
                        "external_dirs": [],
                        "effective_names": ["example"],
                    }
                ),
                "bytes": 120,
                "truncated": False,
            },
            "stderr": {"text": "", "bytes": 0, "truncated": False},
        }

    monkeypatch.setattr(server, "run_ssh", fake_run_ssh)

    payload = await server.export_hermes_snapshot(config, "hermes")

    assert payload["source_id"] == "hermes"
    assert payload["content_fingerprint"] == skill_source_content_fingerprint(config.sources.skills[0])
    assert payload["effective_names"] == ["example"]
    encoded = json.dumps(payload, sort_keys=True)
    assert "/tmp/config.yaml" not in encoded
    assert "/tmp/hermes" not in encoded
    assert "203.0.113.10" not in encoded


@pytest.mark.asyncio
async def test_export_hermes_snapshot_rejects_snapshot_backed_source(tmp_path) -> None:
    payload = _config(tmp_path).model_dump(mode="json")
    payload["sources"]["skills"][0]["state"] = {
        "mode": "snapshot",
        "snapshot_path": str(tmp_path / "state.json"),
    }
    config = ReachConfig.model_validate(payload)

    with pytest.raises(ValueError, match="remote Hermes skill source"):
        await server.export_hermes_snapshot(config, "hermes")


@pytest.mark.asyncio
async def test_export_hermes_snapshot_rejects_unknown_source(tmp_path) -> None:
    config = _config(tmp_path)

    with pytest.raises(ValueError, match="remote Hermes skill source"):
        await server.export_hermes_snapshot(config, "missing")
