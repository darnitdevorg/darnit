"""Tests for darnit.cli module."""

import json
import sys
import tomllib

import pytest

from darnit.cli import (
    create_parser,
    format_result_text,
    format_results_json,
    format_results_text,
    main,
)


def test_install_claude_creates_settings(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    exit_code = main(["install"])

    assert exit_code == 0

    settings_path = tmp_path / ".claude.json"
    assert settings_path.exists()

    data = json.loads(settings_path.read_text())
    assert "mcpServers" in data
    assert "darnit" in data["mcpServers"]
    assert data["mcpServers"]["darnit"]["command"] == "uvx"
    assert data["mcpServers"]["darnit"]["args"] == [
        "--from",
        "darnit-mcp",
        "darnit",
        "serve",
        "--framework",
        "openssf-baseline",
    ]

    assert not any(
        record.levelname == "WARNING" and "deprecated" in record.message.lower() for record in caplog.records
    )

    # The install function emits via logger.info(...), so we need pytest's
    # logging-record capture (caplog), not its stderr-FD capture (capsys).
    # When another test installs a logging handler that intercepts records
    # before they reach the stderr FD, capsys sees nothing while caplog
    # still captures every record. See issue #248 for the full post-mortem.
    assert any("Installed darnit MCP server config" in record.message for record in caplog.records), (
        "expected install confirmation log message was not emitted"
    )


def test_install_claude_alias_emits_deprecation_warning(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    exit_code = main(["install", "--client", "claude", "--mcp-only"])

    assert exit_code == 0
    assert (tmp_path / ".claude.json").exists()
    assert any(record.levelname == "WARNING" and "deprecated" in record.message.lower() for record in caplog.records)


def test_install_claude_desktop_uses_desktop_config(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData" / "Roaming"))
    monkeypatch.setattr(sys, "platform", "win32")

    exit_code = main(["install", "--client", "claude-desktop", "--mcp-only", "--force"])

    assert exit_code == 0

    settings_path = tmp_path / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json"
    assert settings_path.exists()
    data = json.loads(settings_path.read_text())
    assert "darnit" in data["mcpServers"]


def test_install_claude_code_project_writes_mcp_json(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    exit_code = main(["install", "--client", "claude-code", "--project", "--mcp-only"])

    assert exit_code == 0

    mcp_path = tmp_path / ".mcp.json"
    assert mcp_path.exists()
    data = json.loads(mcp_path.read_text())
    assert "darnit" in data["mcpServers"]


def test_install_project_warns_for_non_claude_code(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    exit_code = main(["install", "--client", "cursor", "--project", "--mcp-only", "--force"])

    assert exit_code == 0
    assert (tmp_path / ".cursor" / "mcp.json").exists()
    assert any(record.levelname == "WARNING" and "--project" in record.message for record in caplog.records)


def test_install_cursor_creates_settings(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    exit_code = main(["install", "--client", "cursor"])

    assert exit_code == 0

    settings_path = tmp_path / ".cursor" / "mcp.json"
    assert settings_path.exists()

    data = json.loads(settings_path.read_text())
    assert "darnit" in data["mcpServers"]
    assert (tmp_path / ".cursor" / "skills" / "darnit-audit" / "SKILL.md").is_file()


def test_install_cursor_mcp_only_skips_skills(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    exit_code = main(["install", "--client", "cursor", "--mcp-only"])

    assert exit_code == 0
    assert (tmp_path / ".cursor" / "mcp.json").exists()
    assert not (tmp_path / ".cursor" / "skills").exists()


def test_install_codex_creates_config_and_skills(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    exit_code = main(["install", "--client", "codex"])

    assert exit_code == 0
    config_path = tmp_path / ".codex" / "config.toml"
    assert config_path.is_file()
    data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert data["mcp_servers"]["darnit"] == {
        "command": "uvx",
        "args": ["--from", "darnit-mcp", "darnit", "serve", "--framework", "openssf-baseline"],
    }
    assert (tmp_path / ".codex" / "skills" / "darnit-audit" / "SKILL.md").is_file()


def test_install_codex_respects_codex_home_and_preserves_toml(tmp_path, monkeypatch):
    codex_dir = tmp_path / "custom-codex"
    codex_dir.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_dir))
    config_path = codex_dir / "config.toml"
    config_path.write_text(
        '# keep this comment\nmodel = "gpt-5"\n\n'
        '[mcp_servers.darnit]\ncommand = "old"\nargs = ["serve"]\n\n'
        '[mcp_servers.darnit.env]\nOLD = "1"\n\n'
        '[mcp_servers.other]\ncommand = "npx"\nargs = [\n  "-y",\n  "example",\n]\n',
        encoding="utf-8",
    )

    exit_code = main(["install", "--client", "codex", "--force", "--mcp-only"])

    assert exit_code == 0
    raw = config_path.read_text(encoding="utf-8")
    assert "# keep this comment" in raw
    assert config_path.with_suffix(".toml.bak").is_file()
    data = tomllib.loads(raw)
    assert data["model"] == "gpt-5"
    assert data["mcp_servers"]["other"] == {"command": "npx", "args": ["-y", "example"]}
    assert data["mcp_servers"]["darnit"]["command"] == "uvx"
    assert "env" not in data["mcp_servers"]["darnit"]
    assert not (codex_dir / "skills").exists()


def test_install_codex_invalid_toml_fails_without_backup(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.parent.mkdir()
    config_path.write_text("[broken", encoding="utf-8")

    exit_code = main(["install", "--client", "codex"])

    assert exit_code == 1
    assert config_path.read_text(encoding="utf-8") == "[broken"
    assert not config_path.with_suffix(".toml.bak").exists()


def test_install_codex_from_source_handles_non_bmp_path(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    bin_dir = tmp_path / "🚀" / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    exe_name = "darnit.exe" if sys.platform == "win32" else "darnit"
    exe_path = bin_dir / exe_name
    exe_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))

    exit_code = main(["install", "--client", "codex", "--from-source", "--mcp-only"])

    assert exit_code == 0
    data = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert data["mcp_servers"]["darnit"]["command"] == str(exe_path)


def test_install_opencode_creates_config_and_skills(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    exit_code = main(["install", "--client", "opencode"])

    assert exit_code == 0
    config_path = tmp_path / ".config" / "opencode" / "opencode.json"
    assert config_path.is_file()
    data = json.loads(config_path.read_text(encoding="utf-8"))
    assert data["mcp"]["servers"]["darnit"] == {
        "type": "local",
        "command": ["uvx", "--from", "darnit-mcp", "darnit", "serve", "--framework", "openssf-baseline"],
    }
    assert (tmp_path / ".config" / "opencode" / "skills" / "darnit-audit" / "SKILL.md").is_file()


def test_install_opencode_respects_xdg_and_preserves_settings(tmp_path, monkeypatch):
    xdg_dir = tmp_path / "xdg"
    opencode_dir = xdg_dir / "opencode"
    opencode_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    config_path = opencode_dir / "opencode.json"
    config_path.write_text(
        json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "mcp": {
                    "darnit": {"type": "local", "command": ["old"]},
                    "servers": {"other": {"type": "local", "command": ["npx", "other"]}},
                },
            }
        ),
        encoding="utf-8",
    )

    exit_code = main(["install", "--client", "opencode", "--force", "--mcp-only"])

    assert exit_code == 0
    assert config_path.with_suffix(".json.bak").is_file()
    data = json.loads(config_path.read_text(encoding="utf-8"))
    assert data["$schema"] == "https://opencode.ai/config.json"
    assert "darnit" not in data["mcp"]
    assert data["mcp"]["servers"]["other"] == {"type": "local", "command": ["npx", "other"]}
    assert data["mcp"]["servers"]["darnit"]["type"] == "local"
    assert not (opencode_dir / "skills").exists()


def test_install_opencode_jsonc_with_comments_and_trailing_commas(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    opencode_dir = tmp_path / ".config" / "opencode"
    opencode_dir.mkdir(parents=True)
    jsonc_path = opencode_dir / "opencode.jsonc"
    jsonc_path.write_text(
        '// user comment\n{\n  "$schema": "https://opencode.ai/config.json",\n'
        '  /* block comment */ "model": "anthropic/claude-sonnet-5",\n}\n',
        encoding="utf-8",
    )

    exit_code = main(["install", "--client", "opencode", "--mcp-only"])

    assert exit_code == 0
    assert jsonc_path.with_suffix(".jsonc.bak").is_file()
    assert not (opencode_dir / "opencode.json").exists()
    data = json.loads(jsonc_path.read_text(encoding="utf-8"))
    assert data["$schema"] == "https://opencode.ai/config.json"
    assert data["model"] == "anthropic/claude-sonnet-5"
    assert data["mcp"]["servers"]["darnit"]["type"] == "local"


@pytest.mark.parametrize(("client", "filename"), [("claude-code", ".claude.json"), ("cursor", ".cursor/mcp.json")])
@pytest.mark.parametrize("has_backup", [False, True])
@pytest.mark.parametrize("response", ["n", "", "y", None], ids=["decline", "default", "accept", "force"])
def test_install_overwrite_backup(tmp_path, monkeypatch, client, filename, has_backup, response):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    settings = tmp_path / filename
    settings.parent.mkdir(parents=True, exist_ok=True)
    original = '{"mcpServers": {"darnit": {"command": "old"}}}\n'
    settings.write_text(original)
    backup = settings.with_suffix(settings.suffix + ".bak")
    previous_backup = '{"mcpServers": {}}\n'
    if has_backup:
        backup.write_text(previous_backup)

    def answer(_prompt):
        assert response is not None, "--force must not prompt"
        return response

    monkeypatch.setattr("builtins.input", answer)
    args = ["install", "--client", client, "--mcp-only"]
    if response is None:
        args.append("--force")
    exit_code = main(args)

    if response in ("n", ""):
        assert exit_code == 1
        assert settings.read_text() == original
        assert backup.exists() == has_backup
        if has_backup:
            assert backup.read_text() == previous_backup
    else:
        assert exit_code == 0
        assert backup.read_text() == original
        assert json.loads(settings.read_text())["mcpServers"]["darnit"]["command"] == "uvx"


def test_install_preserves_existing_settings(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    settings_path = tmp_path / ".claude.json"
    settings_path.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {
                    "other": {
                        "command": "example",
                        "args": ["serve"],
                    }
                },
            }
        )
    )

    exit_code = main(["install", "--client", "claude-code", "--force"])

    assert exit_code == 0

    data = json.loads(settings_path.read_text())
    assert data["theme"] == "dark"
    assert "other" in data["mcpServers"]
    assert "darnit" in data["mcpServers"]


@pytest.mark.parametrize("mcp_servers", [[], None, "not-an-object", 1], ids=["list", "null", "string", "number"])
def test_install_rejects_non_object_mcp_servers_without_touching_backup(tmp_path, monkeypatch, caplog, mcp_servers):
    """Invalid mcpServers must fail before the backup or settings file is touched (#1066)."""
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / ".mcp.json"
    original = json.dumps({"mcpServers": mcp_servers})
    settings.write_text(original)
    backup = settings.with_suffix(".json.bak")
    previous_backup = '{"mcpServers":{"docs":{"command":"docs-server"}}}\n'
    backup.write_text(previous_backup)

    exit_code = main(["install", "--client", "claude-code", "--project", "--mcp-only"])

    assert exit_code == 1
    assert settings.read_text() == original
    assert backup.read_text() == previous_backup
    assert "mcpServers" in caplog.text
    assert "JSON object" in caplog.text


@pytest.mark.parametrize("payload", ["[]", "null", '"text"'], ids=["list", "null", "string"])
def test_install_rejects_non_object_settings_without_touching_backup(tmp_path, monkeypatch, caplog, payload):
    """A settings file whose top level is not an object must fail before any write."""
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / ".mcp.json"
    settings.write_text(payload)
    backup = settings.with_suffix(".json.bak")
    previous_backup = '{"mcpServers":{"docs":{"command":"docs-server"}}}\n'
    backup.write_text(previous_backup)

    exit_code = main(["install", "--client", "claude-code", "--project", "--mcp-only"])

    assert exit_code == 1
    assert settings.read_text() == payload
    assert backup.read_text() == previous_backup
    assert "JSON object" in caplog.text


def test_install_invalid_mcp_servers_does_not_create_backup(tmp_path, monkeypatch):
    """A failed validation must not create a new backup either."""
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / ".mcp.json"
    settings.write_text('{"mcpServers":[]}')

    exit_code = main(["install", "--client", "claude-code", "--project", "--mcp-only"])

    assert exit_code == 1
    assert not settings.with_suffix(".json.bak").exists()


@pytest.mark.parametrize(
    ("frameworks", "expected"),
    [
        (["gittuf", "openssf-baseline", "amber"], "openssf-baseline"),
        (["community-spec", "gittuf", "hello", "openssf-baseline"], "openssf-baseline"),
        (["gittuf"], "gittuf"),
        (["community-spec", "gittuf"], None),
    ],
)
def test_default_framework(frameworks, expected):
    from darnit.cli import _default_framework

    assert _default_framework(frameworks) == expected


def _serve_with(monkeypatch, frameworks):
    """Run `darnit serve` with a fake framework list; return (exit code, served names)."""
    served = []

    class _Server:
        def run(self):
            pass

    def fake_create_server(path, **kwargs):
        served.append(path)
        return _Server()

    monkeypatch.setattr("darnit.config.list_available_frameworks", lambda: list(frameworks))
    monkeypatch.setattr("darnit.config.resolve_framework_path", lambda name: name)
    monkeypatch.setattr("darnit.server.create_server", fake_create_server)
    return main(["serve"]), served


def test_serve_defaults_to_the_baseline_not_the_first_name(monkeypatch):
    code, served = _serve_with(monkeypatch, ["gittuf", "openssf-baseline", "amber"])

    assert code == 0
    assert served == ["openssf-baseline"]


def test_serve_refuses_to_guess_between_other_frameworks(monkeypatch, caplog):
    code, served = _serve_with(monkeypatch, ["community-spec", "gittuf"])

    assert code == 1
    assert served == []
    assert any("--framework" in record.message for record in caplog.records)


def test_install_from_source_registers_local_executable(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    exe_name = "darnit.exe" if sys.platform == "win32" else "darnit"
    (bin_dir / exe_name).write_text("")
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))

    exit_code = main(["install", "--mcp-only", "--from-source"])

    assert exit_code == 0
    entry = json.loads((tmp_path / ".claude.json").read_text())["mcpServers"]["darnit"]
    assert entry == {"command": str(bin_dir / exe_name), "args": ["serve", "--framework", "openssf-baseline"]}


def test_install_from_source_falls_back_to_path(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    on_path = tmp_path / "onpath" / "darnit"
    monkeypatch.setattr(sys, "executable", str(tmp_path / "nowhere" / "python"))
    monkeypatch.setattr(
        "darnit.core.executables.find_executable", lambda name, *a, **kw: str(on_path) if name == "darnit" else None
    )

    exit_code = main(["install", "--mcp-only", "--from-source"])

    assert exit_code == 0
    entry = json.loads((tmp_path / ".claude.json").read_text())["mcpServers"]["darnit"]
    assert entry == {"command": str(on_path), "args": ["serve", "--framework", "openssf-baseline"]}


def test_install_from_source_fails_when_executable_is_missing(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "nowhere" / "python"))
    monkeypatch.setattr("darnit.core.executables.find_executable", lambda name, *a, **kw: None)
    settings = tmp_path / ".claude.json"
    settings.write_text('{"mcpServers": {}}')

    exit_code = main(["install", "--mcp-only", "--from-source"])

    assert exit_code == 1
    assert settings.read_text() == '{"mcpServers": {}}'
    assert not settings.with_suffix(".json.bak").exists(), "a failed lookup must not write a backup"
    assert not (tmp_path / ".cursor").exists()
    assert any("--from-source" in record.message for record in caplog.records)


def _config(name="openssf-baseline"):
    from darnit.config import load_effective_config_by_name

    return load_effective_config_by_name(name)


def _controls(name="openssf-baseline"):
    from darnit.config import load_controls_from_effective

    return load_controls_from_effective(_config(name))


def _baseline_controls():
    return _controls()


def _planned_control_ids(caplog: pytest.LogCaptureFixture) -> set[str]:
    """Control IDs the plan command listed, one bullet per control."""
    prefix = "  • "
    found = set()
    for record in caplog.records:
        message = record.message
        if message.startswith(prefix) and ": " in message:
            found.add(message.removeprefix(prefix).split(": ", 1)[0])
    return found


def _run_plan(argv: list[str], caplog: pytest.LogCaptureFixture) -> tuple[int, set[str]]:
    import logging

    caplog.clear()
    with caplog.at_level(logging.INFO):
        code = main(argv)
    return code, _planned_control_ids(caplog)


def test_resolve_profile_ids_selects_the_profile_controls():
    from darnit.cli import _resolve_profile_ids

    controls = _baseline_controls()
    ids = _resolve_profile_ids("level1_quick", _config(), controls)

    assert ids == {c.control_id for c in controls if c.level == 1}
    assert 0 < len(ids) < len(controls)
    assert _resolve_profile_ids("openssf-baseline:level1_quick", _config(), controls) == ids


def test_resolve_profile_ids_reads_the_loaded_framework_config():
    """community-spec defines profiles in its TOML but ships no get_audit_profiles()."""
    from darnit.cli import _resolve_profile_ids

    controls = _controls("community-spec")
    ids = _resolve_profile_ids("required_files", _config("community-spec"), controls)

    assert ids is not None
    assert 0 < len(ids) <= len(controls)


def test_resolve_profile_ids_rejects_an_unknown_profile(caplog):
    from darnit.cli import _resolve_profile_ids

    assert _resolve_profile_ids("no-such-profile", _config(), _baseline_controls()) is None
    assert any("Cannot use profile" in record.message for record in caplog.records)


def test_resolve_profile_ids_rejects_a_framework_without_profiles(caplog):
    from darnit.cli import _resolve_profile_ids

    assert _resolve_profile_ids("level1_quick", _config("testchecks"), []) is None
    assert any("Cannot use profile" in record.message for record in caplog.records)


def test_audit_profile_narrows_the_controls_that_run(tmp_path, monkeypatch):
    """--profile reaches the control filter; before, the flag was parsed and ignored."""
    from darnit import filtering

    seen = {}
    real_filter = filtering.filter_controls

    def spy(controls, filters, include_ids, exclude_ids):
        seen["include_ids"] = include_ids
        return real_filter(controls, filters, include_ids, exclude_ids)

    def fake_audit(**kwargs):
        seen["audit"] = kwargs
        return [], {}

    monkeypatch.setattr("darnit.filtering.filter_controls", spy)
    monkeypatch.setattr("darnit.tools.audit.run_sieve_audit", fake_audit)
    code = main(["audit", "-f", "openssf-baseline", "--profile", "level1_quick", "--no-fail", str(tmp_path)])

    assert code == 0
    level1 = {c.control_id for c in _baseline_controls() if c.level == 1}
    assert seen["include_ids"] == level1
    assert {c.control_id for c in seen["audit"]["controls"]} == level1


def test_audit_profile_with_a_tag_that_leaves_nothing_fails(tmp_path, caplog):
    code = main(["audit", "-f", "openssf-baseline", "--profile", "level1_quick", "-t", "level=3", "--no-fail", str(tmp_path)])

    assert code == 1
    assert any("leave no controls" in record.message for record in caplog.records)


def test_audit_include_with_no_matching_control_fails(tmp_path, caplog):
    code = main(["audit", "-f", "openssf-baseline", "--include", "NOT-A-REAL-CONTROL", "--no-fail", str(tmp_path)])

    assert code == 1
    assert any(
        "No controls match the filters (--include NOT-A-REAL-CONTROL)" in record.message for record in caplog.records
    )


def test_audit_tags_with_no_matching_control_fails(tmp_path, caplog):
    code = main(["audit", "-f", "openssf-baseline", "--tags", "===broken===", "--no-fail", str(tmp_path)])

    assert code == 1
    assert any("No controls match the filters (--tags ===broken===)" in record.message for record in caplog.records)


def test_plan_profile_shows_exactly_level1_quick_controls(tmp_path, caplog):
    """openssf-baseline --profile level1_quick lists that profile and nothing else."""
    from darnit.cli import _resolve_profile_ids

    controls = _baseline_controls()
    expected = {c.control_id for c in controls if c.level == 1}

    assert expected
    assert expected < {c.control_id for c in controls}
    assert _resolve_profile_ids("level1_quick", _config(), controls) == expected

    code, shown = _run_plan(
        ["plan", "-f", "openssf-baseline", "--profile", "level1_quick", str(tmp_path)],
        caplog,
    )

    assert code == 0
    assert shown == expected
    assert "OSPS-BR-02.01" not in shown


def test_plan_profile_shows_community_spec_required_files(tmp_path, caplog):
    """community-spec --profile required_files lists the profile's controls."""
    from darnit.cli import _resolve_profile_ids

    expected = {
        "CSL-01.01",
        "CSL-01.02",
        "CSL-02.01",
        "CSL-03.01",
        "CSL-04.01",
        "CSL-05.01",
    }
    resolved = _resolve_profile_ids("required_files", _config("community-spec"), _controls("community-spec"))
    assert resolved == expected

    code, shown = _run_plan(
        ["plan", "-f", "community-spec", "--profile", "required_files", str(tmp_path)],
        caplog,
    )

    assert code == 0
    assert shown == expected
    assert "CSL-06.01" not in shown


def test_plan_unknown_profile_fails(tmp_path, caplog):
    code, shown = _run_plan(
        ["plan", "-f", "openssf-baseline", "--profile", "no-such-profile", str(tmp_path)],
        caplog,
    )

    assert code == 1
    assert shown == set()
    assert any("Cannot use profile 'no-such-profile'" in record.message for record in caplog.records)


def test_plan_profile_unknown_to_the_loaded_framework_fails(tmp_path, caplog):
    code, shown = _run_plan(
        ["plan", "-f", "community-spec", "--profile", "openssf-baseline:level1_quick", str(tmp_path)],
        caplog,
    )

    assert code == 1
    assert shown == set()
    assert any("Cannot use profile" in record.message for record in caplog.records)


def test_plan_profile_that_selects_no_controls_fails(tmp_path, caplog):
    framework = tmp_path / "empty_profile.toml"
    framework.write_text(
        """[metadata]
name = "empty-profile"
display_name = "Empty Profile"
version = "0.1.0"
description = "A profile whose filters match nothing"

[audit_profiles.nothing]
description = "Matches no controls"
tags = { level = 9 }

[controls."EMP-01"]
name = "Present"
description = "A control the profile does not select"
level = 1
"""
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    code, shown = _run_plan(["plan", "-f", str(framework), "--profile", "nothing", str(repo)], caplog)

    assert code == 1
    assert shown == set()
    assert any("selects no controls" in record.message for record in caplog.records)


def test_plan_profile_and_include_with_no_overlap_fails(tmp_path, caplog):
    code, shown = _run_plan(
        [
            "plan",
            "-f",
            "openssf-baseline",
            "--profile",
            "level1_quick",
            "--include",
            "OSPS-BR-02.01",
            str(tmp_path),
        ],
        caplog,
    )

    assert code == 1
    assert shown == set()
    assert any("no controls in common" in record.message for record in caplog.records)


def test_plan_profile_intersects_include(tmp_path, caplog):
    """--include keeps only the overlap with the profile."""
    code, shown = _run_plan(
        [
            "plan",
            "-f",
            "openssf-baseline",
            "--profile",
            "level1_quick",
            "--include",
            "OSPS-AC-01.01,OSPS-BR-02.01",
            str(tmp_path),
        ],
        caplog,
    )

    assert code == 0
    assert shown == {"OSPS-AC-01.01"}


def test_plan_profile_honors_exclude(tmp_path, caplog):
    expected = {c.control_id for c in _baseline_controls() if c.level == 1} - {"OSPS-AC-01.01"}

    code, shown = _run_plan(
        [
            "plan",
            "-f",
            "openssf-baseline",
            "--profile",
            "level1_quick",
            "--exclude",
            "OSPS-AC-01.01",
            str(tmp_path),
        ],
        caplog,
    )

    assert code == 0
    assert shown == expected


def test_plan_profile_honors_tags(tmp_path, caplog):
    expected = {c.control_id for c in _baseline_controls() if c.level == 1 and c.domain == "AC"}
    assert expected
    assert "OSPS-BR-01.01" not in expected

    code, shown = _run_plan(
        ["plan", "-f", "openssf-baseline", "--profile", "level1_quick", "-t", "domain=AC", str(tmp_path)],
        caplog,
    )

    assert code == 0
    assert shown == expected


def test_plan_profile_combines_include_exclude_and_tags(tmp_path, caplog):
    """Each filter removes a control the others would have kept."""
    code, shown = _run_plan(
        [
            "plan",
            "-f",
            "openssf-baseline",
            "--profile",
            "level1_quick",
            "--include",
            "OSPS-AC-01.01,OSPS-AC-03.01,OSPS-BR-01.01,OSPS-AC-04.01",
            "--exclude",
            "OSPS-AC-03.01",
            "-t",
            "domain=AC",
            str(tmp_path),
        ],
        caplog,
    )

    assert code == 0
    assert shown == {"OSPS-AC-01.01"}


def test_plan_profile_and_tag_that_leaves_nothing_fails(tmp_path, caplog):
    code, shown = _run_plan(
        ["plan", "-f", "openssf-baseline", "--profile", "level1_quick", "-t", "level=3", str(tmp_path)],
        caplog,
    )

    assert code == 1
    assert shown == set()
    assert any("leave no controls" in record.message for record in caplog.records)


def test_plan_include_with_no_matching_control_fails(tmp_path, caplog):
    code, shown = _run_plan(
        ["plan", "-f", "openssf-baseline", "--include", "NOT-A-REAL-CONTROL", str(tmp_path)],
        caplog,
    )

    assert code == 1
    assert shown == set()
    assert any(
        "No controls match the filters (--include NOT-A-REAL-CONTROL)" in record.message for record in caplog.records
    )


def test_plan_profile_include_excluded_entirely_fails(tmp_path, caplog):
    code, shown = _run_plan(
        [
            "plan",
            "-f",
            "openssf-baseline",
            "--profile",
            "level1_quick",
            "--include",
            "OSPS-AC-01.01",
            "--exclude",
            "OSPS-AC-01.01",
            str(tmp_path),
        ],
        caplog,
    )

    assert code == 1
    assert shown == set()
    assert any("leave no controls" in record.message for record in caplog.records)


def test_plan_profile_includes_controls_with_no_level(tmp_path, caplog):
    """A profile can select a control that declares no maturity level."""
    framework = tmp_path / "unleveled.toml"
    framework.write_text(
        """[metadata]
name = "unleveled-profile"
display_name = "Unleveled Profile"
version = "0.1.0"
description = "Profile selects a control with no level"

[audit_profiles.only_unleveled]
description = "The control with no level"
controls = ["MIX-NONE"]

[controls."MIX-01"]
name = "LevelOne"
description = "Has a level"
level = 1

[controls."MIX-NONE"]
name = "Unleveled"
description = "Control without a level"
"""
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    code, shown = _run_plan(
        ["plan", "-f", str(framework), "--profile", "only_unleveled", str(repo)],
        caplog,
    )

    assert code == 0
    assert shown == {"MIX-NONE"}
    assert "No level (1 controls):" in caplog.text
    assert "Level 1" not in caplog.text


def test_plan_without_profile_lists_controls_a_profile_would_omit(tmp_path, caplog):
    """Omitting --profile still plans the whole framework."""
    expected = {c.control_id for c in _baseline_controls()}

    code, shown = _run_plan(["plan", "-f", "openssf-baseline", str(tmp_path)], caplog)

    assert code == 0
    assert shown == expected
    assert "OSPS-AC-01.01" in shown
    assert "OSPS-BR-02.01" in shown


def test_profiles_command_lists_profiles_from_the_framework_config(caplog):
    code = main(["profiles", "--impl", "community-spec"])

    assert code == 0
    assert any("required_files" in record.message for record in caplog.records)


def test_audit_with_an_unknown_profile_fails_before_running(tmp_path):
    assert main(["audit", "-f", "openssf-baseline", "--profile", "no-such-profile", "--no-fail", str(tmp_path)]) == 1


def _path_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.message for r in caplog.records if r.levelname == "ERROR" and r.message.startswith("Repository path")]


def test_audit_with_a_file_path_fails_without_a_traceback(tmp_path, caplog):
    """#919: a file is not a repository; before, git raised NotADirectoryError."""
    file_path = tmp_path / "README.md"
    file_path.write_text("not a repository\n")

    code = main(["audit", "-f", "openssf-baseline", "--no-fail", str(file_path)])

    assert code == 1
    assert _path_errors(caplog) == [f"Repository path is not a directory: {file_path.resolve()}"]


def test_plan_with_a_missing_path_fails(tmp_path, caplog):
    """#919: plan used to print a plan for a path that does not exist."""
    missing = tmp_path / "no-such-dir"

    code, shown = _run_plan(["plan", "-f", "openssf-baseline", str(missing)], caplog)

    assert code == 1
    assert shown == set()
    assert _path_errors(caplog) == [f"Repository path not found: {missing.resolve()}"]


def test_plan_with_a_file_path_fails(tmp_path, caplog):
    file_path = tmp_path / "README.md"
    file_path.write_text("not a repository\n")

    code, shown = _run_plan(["plan", "-f", "openssf-baseline", str(file_path)], caplog)

    assert code == 1
    assert shown == set()
    assert _path_errors(caplog) == [f"Repository path is not a directory: {file_path.resolve()}"]


def test_audit_with_a_directory_path_still_runs(tmp_path, monkeypatch, caplog):
    seen = {}

    def fake_audit(**kwargs):
        seen["local_path"] = kwargs["local_path"]
        return [], {}

    monkeypatch.setattr("darnit.tools.audit.run_sieve_audit", fake_audit)
    code = main(["audit", "-f", "openssf-baseline", "--no-fail", str(tmp_path)])

    assert code == 0
    assert seen["local_path"] == str(tmp_path.resolve())
    assert _path_errors(caplog) == []


def test_plan_with_a_directory_path_still_plans(tmp_path, caplog):
    code, shown = _run_plan(["plan", "-f", "openssf-baseline", str(tmp_path)], caplog)

    assert code == 0
    assert shown == {c.control_id for c in _baseline_controls()}
    assert _path_errors(caplog) == []


def test_init_with_a_missing_path_fails(tmp_path, caplog, capsys):
    """#1259: init used to explain claims for a path that does not exist, exit 0."""
    missing = tmp_path / "no-such-dir"

    code = main(["init", str(missing)])

    assert code == 1
    assert capsys.readouterr().out == ""
    assert _path_errors(caplog) == [f"Repository path not found: {missing.resolve()}"]


def test_init_with_a_file_path_fails(tmp_path, caplog, capsys):
    file_path = tmp_path / "README.md"
    file_path.write_text("not a repository\n")

    code = main(["init", str(file_path)])

    assert code == 1
    assert capsys.readouterr().out == ""
    assert _path_errors(caplog) == [f"Repository path is not a directory: {file_path.resolve()}"]


def test_init_with_a_directory_path_still_explains(tmp_path, caplog, capsys):
    code = main(["init", str(tmp_path)])

    assert code == 0
    assert str(tmp_path.resolve() / ".project" / "darnit.yaml") in capsys.readouterr().out
    assert _path_errors(caplog) == []


class TestCreateParser:
    """Tests for CLI argument parsing."""

    @pytest.mark.unit
    def test_audit_command_parses_repo_path(self):
        """The audit command accepts a repository path positional argument."""
        args = create_parser().parse_args(["audit", "."])

        assert args.command == "audit"
        assert args.repo_path == "."

    @pytest.mark.unit
    def test_serve_command_parses_without_config(self):
        """The serve command parses with default optional arguments."""
        args = create_parser().parse_args(["serve"])

        assert args.command == "serve"
        assert args.config is None
        assert args.framework is None

    @pytest.mark.unit
    def test_validate_command_parses_framework_path(self):
        """The validate command requires a framework path argument."""
        args = create_parser().parse_args(["validate", "path/to/config.toml"])

        assert args.command == "validate"
        assert args.framework_path == "path/to/config.toml"

    @pytest.mark.unit
    def test_audit_command_parses_flags(self):
        """The audit command keeps framework, tag, and output flags."""
        args = create_parser().parse_args(["audit", "-f", "openssf-baseline", "-t", "level:1", "-o", "json", "."])

        assert args.command == "audit"
        assert args.framework == "openssf-baseline"
        assert args.tags == ["level:1"]
        assert args.output == "json"
        assert args.repo_path == "."

    @pytest.mark.unit
    def test_plan_command_parses_include_and_exclude(self):
        """The plan command keeps include/exclude filter arguments."""
        args = create_parser().parse_args(["plan", "--include", "AC", "--exclude", "VM", "."])

        assert args.command == "plan"
        assert args.include == "AC"
        assert args.exclude == "VM"
        assert args.repo_path == "."

    @pytest.mark.unit
    def test_main_without_subcommand_prints_help_and_returns_zero(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ):
        """Running with no subcommand prints help instead of failing."""
        monkeypatch.setattr("darnit.cli.configure_logging", lambda level: None)

        exit_code = main([])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "usage:" in captured.out
        assert "Declarative compliance auditing for software projects" in captured.out

    @pytest.mark.unit
    def test_audit_command_parses_profile_flag(self):
        """The audit command accepts --profile flag."""
        args = create_parser().parse_args(["audit", "--profile", "level1_quick", "."])

        assert args.command == "audit"
        assert args.profile == "level1_quick"

    @pytest.mark.unit
    def test_audit_command_parses_profile_short_flag(self):
        """The audit command accepts -p short flag for profile."""
        args = create_parser().parse_args(["audit", "-p", "access_control", "."])

        assert args.profile == "access_control"

    @pytest.mark.unit
    def test_plan_command_parses_profile_flag(self):
        """The plan command accepts --profile flag."""
        args = create_parser().parse_args(["plan", "--profile", "security_critical", "."])

        assert args.command == "plan"
        assert args.profile == "security_critical"

    @pytest.mark.unit
    def test_profiles_command_parses(self):
        """The profiles command parses without arguments."""
        args = create_parser().parse_args(["profiles"])

        assert args.command == "profiles"

    @pytest.mark.unit
    def test_profiles_command_parses_impl_flag(self):
        """The profiles command accepts --impl flag."""
        args = create_parser().parse_args(["profiles", "--impl", "openssf-baseline"])

        assert args.command == "profiles"
        assert args.impl == "openssf-baseline"


class TestFormatting:
    """Tests for CLI output formatting helpers."""

    @pytest.mark.unit
    def test_format_result_text_includes_control_id(self):
        """A formatted result line includes the control ID and details."""
        rendered = format_result_text(
            {
                "id": "OSPS-AC-01.01",
                "status": "PASS",
                "details": "Control satisfied",
            }
        )

        assert "OSPS-AC-01.01" in rendered
        assert "PASS" in rendered
        assert "Control satisfied" in rendered

    @pytest.mark.unit
    def test_format_results_json_returns_valid_json(self):
        """format_results_json returns a valid payload with summary counts.

        Note: the audit pipeline emits ``"N/A"`` (with slash) for excluded
        controls; the pre-feature-022 code compared against ``"NA"`` (typo)
        and the ``na`` count was always 0. Feature 022's CheckStatus Literal
        surfaced the typo; the test now uses the correct wire value.
        """
        rendered = format_results_json(
            [
                {"id": "PASS-01", "status": "PASS", "details": "", "level": 1},
                {"id": "FAIL-01", "status": "FAIL", "details": "", "level": 1},
                {"id": "WARN-01", "status": "WARN", "details": "", "level": 1},
                {"id": "NA-01", "status": "N/A", "details": "", "level": 1},
                {
                    "id": "ERROR-01",
                    "status": "ERROR",
                    "details": "Command not found: zizmor",
                    "level": 1,
                    "error_class": "not_found",
                },
                {"id": "PENDING-01", "status": "PENDING", "pending": {"kind": "llm_judgment"}, "details": "", "level": 1},
            ],
            "openssf-baseline",
        )
        payload = json.loads(rendered)

        assert payload["framework"] == "openssf-baseline"
        assert len(payload["results"]) == 6
        assert payload["summary"] == {
            "total": 6,
            "pass": 1,
            "fail": 1,
            "warn": 1,
            "na": 1,
            "error": 1,
            "pending": 1,
        }
        assert payload["summary"]["error"] == 1
        assert payload["summary"]["pending"] == 1


@pytest.mark.unit
def test_audit_command_parses_show_all():
    """The audit command accepts --show-all."""
    args = create_parser().parse_args(["audit", "--show-all", "."])
    assert args.command == "audit"
    assert args.show_all is True


@pytest.mark.unit
def test_audit_show_all_defaults_false():
    """--show-all defaults to False."""
    args = create_parser().parse_args(["audit", "."])
    assert args.show_all is False


@pytest.mark.unit
def test_format_results_text_truncates_passes_by_default():
    """By default the passed section truncates past 10 with a hint."""
    results = [{"id": f"OSPS-X-{i:02d}", "status": "PASS", "details": "ok"} for i in range(15)]
    rendered = format_results_text(results, "openssf-baseline")
    assert "... and 5 more" in rendered
    assert "--show-all" in rendered


@pytest.mark.unit
def test_format_results_text_show_all_lists_every_check():
    """--show-all lists all passes (no truncation) and includes N/A checks."""
    results = [{"id": f"OSPS-X-{i:02d}", "status": "PASS", "details": "ok"} for i in range(15)]
    results.append({"id": "OSPS-NA-01.01", "status": "N/A", "details": "not applicable"})
    rendered = format_results_text(results, "openssf-baseline", show_all=True)
    assert "... and" not in rendered
    for i in range(15):
        assert f"OSPS-X-{i:02d}" in rendered
    assert "OSPS-NA-01.01" in rendered


def _mixed_results() -> list[dict]:
    """One result per CheckStatus, so no bucket can hide behind another."""
    return [
        {"id": "OSPS-PASS-01.01", "status": "PASS", "details": "satisfied", "level": 1},
        {"id": "OSPS-FAIL-01.01", "status": "FAIL", "details": "not satisfied", "level": 1},
        {"id": "OSPS-WARN-01.01", "status": "WARN", "details": "needs verification", "level": 1},
        {"id": "OSPS-NA-01.01", "status": "N/A", "details": "not applicable", "level": 1},
        {
            "id": "OSPS-BR-01.01",
            "status": "ERROR",
            "details": "Command not found: zizmor",
            "level": 1,
            "error_class": "not_found",
        },
        {
            "id": "OSPS-LLM-01.01",
            "status": "PENDING",
            "pending": {"kind": "llm_judgment"},
            "details": "Awaiting LLM analysis",
            "level": 1,
        },
    ]


@pytest.mark.unit
def test_format_results_text_shows_errors_without_show_all():
    """ERROR results are shown without --show-all."""
    rendered = format_results_text(_mixed_results(), "openssf-baseline")

    assert "--- Errors (1) ---" in rendered
    assert "OSPS-BR-01.01" in rendered
    assert "Command not found: zizmor" in rendered
    assert "[not_found]" in rendered


@pytest.mark.unit
def test_format_results_text_shows_pending_without_show_all():
    """PENDING results are shown without --show-all."""
    rendered = format_results_text(_mixed_results(), "openssf-baseline")

    assert "--- Pending (1) ---" in rendered
    assert "OSPS-LLM-01.01" in rendered
    assert "Awaiting LLM analysis" in rendered


@pytest.mark.unit
def test_format_results_text_summary_counts_account_for_total():
    """The summary includes every status count."""
    rendered = format_results_text(_mixed_results(), "openssf-baseline")

    assert "Total: 6 | Pass: 1 | Fail: 1 | Warn: 1 | N/A: 1 | Error: 1 | Pending: 1" in rendered


@pytest.mark.unit
def test_format_results_text_show_all_does_not_duplicate_sections():
    """--show-all does not duplicate ERROR or PENDING results."""
    rendered = format_results_text(_mixed_results(), "openssf-baseline", show_all=True)

    assert rendered.count("OSPS-BR-01.01") == 1
    assert rendered.count("OSPS-LLM-01.01") == 1
    assert rendered.count("--- Errors (1) ---") == 1
    assert rendered.count("--- Pending (1) ---") == 1
    assert "--- ERROR (" not in rendered
    assert "--- PENDING (" not in rendered
    assert "--- N/A (1) ---" in rendered
    assert rendered.count("OSPS-NA-01.01") == 1


@pytest.mark.unit
def test_audit_text_output_survives_a_stdout_that_cannot_encode_the_icons(tmp_path, monkeypatch):
    """A piped or redirected stdout on Windows can fall back to cp1252, which
    can't encode the status icons format_result_text uses. cmd_audit must
    replace what the stream can't encode instead of crashing."""
    import io

    def fake_audit(**kwargs):
        return _mixed_results(), {}

    monkeypatch.setattr("darnit.tools.audit.run_sieve_audit", fake_audit)

    cp1252_stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", cp1252_stdout)

    code = main(["audit", "-f", "openssf-baseline", "--no-fail", str(tmp_path)])

    assert code == 0
    cp1252_stdout.flush()
    rendered = cp1252_stdout.buffer.getvalue().decode("cp1252")
    assert "OSPS-FAIL-01.01" in rendered
    assert "?" in rendered  # unencodable icons replaced, not raised


@pytest.mark.unit
def test_validate_command_executes_on_all_shipped_frameworks():
    """`darnit validate` succeeds on every shipped framework TOML."""
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    shipped_tomls = sorted(repo_root.glob("packages/*/src/*/*.toml"))
    assert len(shipped_tomls) >= 6

    for toml_path in shipped_tomls:
        exit_code = main(["validate", str(toml_path)])
        assert exit_code == 0, f"Validation failed for {toml_path}"


@pytest.mark.unit
def test_plan_command_executes_on_all_shipped_frameworks(tmp_path):
    """`darnit plan` succeeds on all registered framework implementations."""
    from darnit.core.discovery import discover_implementations

    impls = discover_implementations()
    assert "openssf-baseline" in impls

    for name in sorted(impls):
        exit_code = main(["plan", "-f", name, str(tmp_path)])
        assert exit_code == 0, f"Plan failed for framework {name}"


@pytest.mark.unit
def test_validate_and_plan_sort_with_unleveled_controls_last(tmp_path, caplog):
    """Controls mixing int levels and None are sorted with None last without TypeError."""
    import logging

    framework_file = tmp_path / "mixed_levels.toml"
    framework_file.write_text(
        """[metadata]
name = "mixed-levels"
display_name = "Mixed Levels"
version = "0.1.0"
description = "Test framework with mixed levels"

[controls."MIX-01"]
name = "LevelOne"
description = "First level control"
level = 1

[controls."MIX-02"]
name = "LevelTwo"
description = "Second level control"
tags = { level = 2 }

[controls."MIX-NONE"]
name = "Unleveled"
description = "Control without a level"
"""
    )

    with caplog.at_level(logging.INFO):
        exit_code = main(["validate", str(framework_file)])
    assert exit_code == 0
    assert "L1=1, L2=1, none=1" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.INFO):
        repo = tmp_path / "repo"
        repo.mkdir()
        plan_exit = main(["plan", "-f", str(framework_file), str(repo)])
    assert plan_exit == 0
    assert "Level 1 (1 controls):" in caplog.text
    assert "Level 2 (1 controls):" in caplog.text
    assert "No level (1 controls):" in caplog.text

    idx_l1 = caplog.text.index("Level 1")
    idx_l2 = caplog.text.index("Level 2")
    idx_none = caplog.text.index("No level")
    assert idx_l1 < idx_l2 < idx_none


@pytest.mark.unit
@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ('handler = "file_exist"\nfiles = ["README.md"]', "step type 'file_exist' is not registered"),
        ('handler = "file_exists"\nfils = ["README.md"]', "unknown step key 'fils'"),
        ('handler = "exec"\ncommand = ["echo", "ok"]\ncache_key = "shared"', "unknown step key 'cache_key'"),
        # The loader only warns here and drops the control.
        ('handler = "exec"\ncommand = "echo \\"abc"', "Control 'TY-01' could not be loaded"),
    ],
)
def test_validate_rejects_steps_that_audit_would_reject(tmp_path, caplog, step, expected):
    """`darnit validate` runs the same step checks as audit instead of calling the file valid."""
    framework_file = tmp_path / "typo.toml"
    framework_file.write_text(
        f"""[metadata]
name = "typo"
display_name = "Typo"
version = "0.1.0"

[controls."TY-01"]
name = "ReadmeExists"
description = "Repository has a README"

[[controls."TY-01".passes]]
{step}
"""
    )

    assert main(["validate", str(framework_file)]) == 1
    assert expected in caplog.text


@pytest.mark.unit
def test_validate_accepts_mcp_cache_key(tmp_path):
    framework_file = tmp_path / "mcp-cache.toml"
    framework_file.write_text(
        """[metadata]
name = "mcp-cache"
display_name = "MCP cache"
version = "0.1.0"

[controls."MCP-01"]
name = "McpEvidence"
description = "Attach MCP evidence"

[[controls."MCP-01".passes]]
handler = "mcp"
server = "scorecard"
tool = "get_repo_score"
args = {}
cache_key = "scorecard-report"
optional = true
concludes = []
"""
    )

    assert main(["validate", str(framework_file)]) == 0


@pytest.mark.unit
def test_audit_fails_closed_on_invalid_control_level(tmp_path, caplog):
    """Audit rejects frameworks with control levels outside 1-3 instead of dropping them (fixes #701)."""
    import logging

    framework_file = tmp_path / "invalid_level.toml"
    framework_file.write_text(
        """[metadata]
name = "invalid-level"
display_name = "Invalid Level"
version = "0.1.0"
description = "Framework with invalid control level"

[controls."INVALID-01"]
name = "LevelFour"
description = "Control declaring level 4"
tags = { level = 4 }

[[controls."INVALID-01".passes]]
handler = "file_exists"
files = ["nonexistent.txt"]
"""
    )

    with caplog.at_level(logging.ERROR):
        repo = tmp_path / "repo"
        repo.mkdir()
        exit_code = main(["audit", "-f", str(framework_file), "-o", "json", "--no-fail", str(repo)])
    assert exit_code == 1
    assert "Invalid control level 4" in caplog.text

@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "plan"])
@pytest.mark.parametrize(
    "tag, message",
    [
        ("level=abc", "level must be an integer, got 'abc'"),
        ("level=1.5", "level must be an integer, got '1.5'"),
        ("severity=high", "severity must be a number, got 'high'"),
    ],
)
def test_invalid_tag_value_fails_with_an_error_instead_of_a_traceback(command, tag, message, tmp_path, caplog):
    """An invalid level or severity in --tags exits 1 with a clear error (fixes #860)."""
    import logging

    with caplog.at_level(logging.ERROR):
        code = main([command, "-f", "openssf-baseline", "-t", tag, str(tmp_path)])

    assert code == 1
    assert message in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "plan"])
@pytest.mark.parametrize("missing", ["nope.toml", "sub/nope"])
def test_missing_framework_file_is_reported_as_not_found(command, missing, tmp_path, caplog):
    """A -f value that reads as a path but names no file is reported as missing (fixes #945)."""
    import logging

    framework = tmp_path / missing
    repo = tmp_path / "repo"
    repo.mkdir()
    argv = [command, "-f", str(framework), str(repo)]
    if command == "audit":
        argv.insert(-1, "--no-fail")

    with caplog.at_level(logging.ERROR):
        code = main(argv)

    errors = [record.message for record in caplog.records if record.levelno >= logging.ERROR]
    assert code == 1
    assert errors == [f"Framework file not found: {framework}"]
    assert "not accepted here" not in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "plan"])
def test_controls_that_fail_to_load_are_reported_without_a_traceback(command, tmp_path, caplog):
    """A step the control loader refuses exits 1 with the loader's message, not a traceback."""
    import logging

    framework = tmp_path / "typo.toml"
    framework.write_text(
        """[metadata]
name = "typo"
display_name = "Typo"
version = "0.1.0"
description = "A file_exists step with a misspelled key"

[controls."TYPO-01"]
name = "ReadmeExists"
description = "Repository has a README"
tags = { level = 1 }

[[controls."TYPO-01".passes]]
handler = "file_exists"
files = ["README.md"]
exsitence = true
"""
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    argv = [command, "-f", str(framework), str(repo)]
    if command == "audit":
        argv.insert(-1, "--no-fail")
    else:
        # plan loads the controls only to resolve a profile
        argv.insert(-1, "--profile")
        argv.insert(-1, "any")

    with caplog.at_level(logging.ERROR):
        code = main(argv)

    assert code == 1
    assert "unknown step key 'exsitence'" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "plan"])
def test_existing_framework_file_outside_the_repo_still_loads(command, tmp_path, monkeypatch):
    """A framework file given by path, outside the audited repository, is still loaded (#945)."""
    import shutil

    from darnit.config import resolve_framework_path

    source = resolve_framework_path("openssf-baseline")
    framework_dir = tmp_path / "fw"
    framework_dir.mkdir()
    shutil.copy(source, framework_dir / source.name)
    shutil.copytree(source.parent / "templates", framework_dir / "templates")
    repo = tmp_path / "repo"
    repo.mkdir()

    seen = {}

    def fake_audit(**kwargs):
        seen["controls"] = kwargs["controls"]
        return [], {}

    monkeypatch.setattr("darnit.tools.audit.run_sieve_audit", fake_audit)
    argv = [command, "-f", str(framework_dir / source.name), str(repo)]
    if command == "audit":
        argv.insert(-1, "--no-fail")

    assert main(argv) == 0
    if command == "audit":
        assert seen["controls"]


@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "plan"])
def test_unknown_framework_name_is_still_reported_by_name(command, tmp_path, caplog):
    """A plain unknown name keeps the registry lookup and its message (#945)."""
    import logging

    argv = [command, "-f", "no-such-framework", str(tmp_path)]
    if command == "audit":
        argv.insert(-1, "--no-fail")

    with caplog.at_level(logging.ERROR):
        code = main(argv)

    assert code == 1
    assert "Framework 'no-such-framework' not found" in caplog.text
    assert "Framework file not found" not in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize(
    "value",
    ["OSPS-AC-01.01,OSPS-AC-02.01", "OSPS-AC-01.01, OSPS-AC-02.01", " OSPS-AC-01.01 ,  OSPS-AC-02.01 "],
)
def test_plan_include_ignores_whitespace_around_control_ids(value, tmp_path, caplog):
    """--include selects every listed control, with or without spaces after the commas."""
    code, shown = _run_plan(["plan", "-f", "openssf-baseline", "--include", value, str(tmp_path)], caplog)

    assert code == 0
    assert shown == {"OSPS-AC-01.01", "OSPS-AC-02.01"}


@pytest.mark.unit
def test_plan_exclude_ignores_whitespace_around_control_ids(tmp_path, caplog):
    """--exclude removes every listed control, with or without spaces after the commas."""
    _, baseline = _run_plan(["plan", "-f", "openssf-baseline", str(tmp_path)], caplog)
    caplog.clear()
    code, shown = _run_plan(
        ["plan", "-f", "openssf-baseline", "--exclude", "OSPS-AC-01.01, OSPS-AC-02.01", str(tmp_path)],
        caplog,
    )

    assert code == 0
    assert {"OSPS-AC-01.01", "OSPS-AC-02.01"} <= baseline
    assert shown == baseline - {"OSPS-AC-01.01", "OSPS-AC-02.01"}


@pytest.mark.unit
def test_audit_include_and_exclude_ignore_whitespace_around_control_ids(tmp_path, monkeypatch):
    """audit passes trimmed control IDs to the control filter, so "A, B" selects both."""
    from darnit import filtering

    seen = {}
    real_filter = filtering.filter_controls

    def spy(controls, filters, include_ids, exclude_ids):
        seen["include_ids"] = include_ids
        seen["exclude_ids"] = exclude_ids
        return real_filter(controls, filters, include_ids, exclude_ids)

    monkeypatch.setattr("darnit.filtering.filter_controls", spy)
    monkeypatch.setattr("darnit.tools.audit.run_sieve_audit", lambda **kwargs: ([], {}))
    code = main(
        [
            "audit",
            "-f",
            "openssf-baseline",
            "--include",
            "OSPS-AC-01.01, OSPS-AC-02.01",
            "--exclude",
            "OSPS-AC-02.01, OSPS-BR-02.01",
            "--no-fail",
            str(tmp_path),
        ]
    )

    assert code == 0
    assert seen["include_ids"] == {"OSPS-AC-01.01", "OSPS-AC-02.01"}
    assert seen["exclude_ids"] == {"OSPS-AC-02.01", "OSPS-BR-02.01"}


def _all_pass_audit(controls, **_kwargs):
    """A stand-in audit in which every selected control passes."""
    return (
        [{"id": c.control_id, "status": "PASS", "details": "", "level": c.level} for c in controls],
        {},
    )


@pytest.mark.unit
def test_format_results_json_labels_a_deterministic_test_run():
    payload = json.loads(format_results_json([], "openssf-baseline"))

    assert payload["run_mode"] == "deterministic-test"


@pytest.mark.unit
def test_format_results_text_labels_a_deterministic_test_run():
    rendered = format_results_text([], "openssf-baseline")

    assert "Run mode: deterministic-test (development/test run, not a compliance result)" in rendered
    assert "darnit serve" in rendered
    assert "darnit harness" in rendered


def test_audit_json_makes_no_compliance_claim_even_when_every_check_passes(tmp_path, monkeypatch, capsys):
    """Even an all-PASS deterministic run reports no compliant level and no attestation."""
    monkeypatch.setattr(
        "darnit.tools.audit.run_sieve_audit",
        lambda **kwargs: _all_pass_audit(kwargs["controls"]),
    )

    code = main(["audit", "-f", "openssf-baseline", "-o", "json", "--profile", "level1_quick", str(tmp_path)])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["run_mode"] == "deterministic-test"
    assert payload["summary"]["pass"] == payload["summary"]["total"] > 0
    claim_keys = [k for k in payload if "complian" in k.lower() or "attest" in k.lower() or "level" in k.lower()]
    assert claim_keys == []


def test_audit_text_makes_no_compliance_claim_even_when_every_check_passes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        "darnit.tools.audit.run_sieve_audit",
        lambda **kwargs: _all_pass_audit(kwargs["controls"]),
    )

    code = main(["audit", "-f", "openssf-baseline", "--profile", "level1_quick", str(tmp_path)])
    out = capsys.readouterr().out

    assert code == 0
    assert "not a compliance result" in out
    assert "Compliant" not in out
    assert "attestation" not in out.lower()


@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "run"])
def test_audit_and_run_help_describe_a_test_tool(command, capsys):
    with pytest.raises(SystemExit):
        main([command, "--help"])
    help_text = " ".join(capsys.readouterr().out.split())

    assert "Development/test tool" in help_text
    assert "not a compliance result" in help_text
    assert "darnit serve" in help_text
    assert "darnit harness" in help_text


def test_run_summary_counts_every_status(tmp_path, monkeypatch, capsys):
    """Every result lands in one bucket of the `darnit run` summary, so the buckets add up to Total."""
    from dataclasses import replace

    def fake_audit(state):
        return replace(
            state,
            audit_results=[
                {"id": "A", "status": "PASS", "details": ""},
                {"id": "B", "status": "PENDING", "pending": {"kind": "llm_judgment"}, "details": ""},
                {"id": "C", "status": "PENDING", "pending": {"kind": "confirmation"}, "details": ""},
                {"id": "D", "status": "ERROR", "details": ""},
                {"id": "E", "status": "N/A", "details": ""},
            ],
        )

    monkeypatch.setattr("darnit.agent.graph.audit", fake_audit)
    monkeypatch.setattr("darnit.agent.graph.route", lambda state: "end")

    code = main(["run", "--framework", "testchecks", "--feedback", "noninteractive", str(tmp_path)])
    out = capsys.readouterr().out

    assert code == 0
    assert "  Total   : 5" in out
    assert "  Passed  : 1" in out
    assert "  Failed  : 0" in out
    assert "  Warned  : 0" in out
    assert "  Pending : 2" in out
    assert "  Errored : 1" in out
    assert "  N/A     : 1" in out


@pytest.mark.unit
@pytest.mark.parametrize("command", ["audit", "plan"])
def test_audit_and_plan_reject_directory_framework_cleanly(tmp_path, caplog, command):
    """Passing a directory as -f/--framework returns exit code 1 without an unhandled traceback."""
    repo = tmp_path / "repo"
    repo.mkdir()
    framework_dir = tmp_path / "framework_dir"
    framework_dir.mkdir()

    code = main([command, "-f", str(framework_dir), str(repo)])

    assert code == 1
    assert "directory" in caplog.text.lower()


@pytest.mark.unit
def test_validate_rejects_directory_framework_cleanly(tmp_path, caplog):
    framework_dir = tmp_path / "framework_dir"
    framework_dir.mkdir()

    code = main(["validate", str(framework_dir)])

    assert code == 1
    assert "directory" in caplog.text.lower()


@pytest.mark.unit
def test_audit_output_markdown_and_sarif(tmp_path, capsys):
    """CLI audit supports -o markdown and -o sarif labeled as deterministic-test."""
    framework_file = tmp_path / "sample_framework.toml"
    framework_file.write_text(
        """[metadata]
name = "sample-framework"
display_name = "Sample Framework"
version = "0.1.0"
description = "Sample framework for CLI output tests"

[controls."SMP-01"]
name = "ReadmeExists"
description = "Repository must have a README.md"
level = 1

[[controls."SMP-01".passes]]
handler = "file_exists"
files = ["README.md"]
"""
    )

    repo = tmp_path / "repo"
    repo.mkdir()

    md_exit = main(["audit", "-f", str(framework_file), "-o", "markdown", "--no-fail", str(repo)])
    assert md_exit == 0
    md_out = capsys.readouterr().out
    assert "# Sample Framework Audit Report" in md_out
    assert "deterministic-test" in md_out
    assert "not a compliance result" in md_out
    assert "Compliant" not in md_out
    assert "SMP-01" in md_out

    sarif_exit = main(["audit", "-f", str(framework_file), "-o", "sarif", "--no-fail", str(repo)])
    assert sarif_exit == 0
    sarif_doc = json.loads(capsys.readouterr().out)
    assert sarif_doc["version"] == "2.1.0"
    assert "sarif-2.1.0.json" in sarif_doc["$schema"]
    assert len(sarif_doc["runs"]) == 1
    run = sarif_doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "sample-framework"
    assert run["properties"]["run_mode"] == "deterministic-test"
    assert "compliance" not in run["properties"]
    assert any(r["ruleId"] == "SMP-01" for r in run["results"])
    assert "locations" not in run["results"][0]


@pytest.mark.unit
def test_audit_output_markdown_respects_filtered_level_and_no_compliance_claim(tmp_path, monkeypatch, capsys):
    """CLI audit -o markdown reports filtered level without making a compliance claim."""
    monkeypatch.setattr(
        "darnit.tools.audit.run_sieve_audit",
        lambda **kwargs: _all_pass_audit(kwargs["controls"]),
    )

    exit_code = main(
        [
            "audit",
            "-f",
            "openssf-baseline",
            "-t",
            "level=1",
            "--include",
            "OSPS-DO-01.01",
            "-o",
            "markdown",
            "--no-fail",
            str(tmp_path),
        ]
    )
    assert exit_code == 0
    md_out = capsys.readouterr().out
    assert "**Level Assessed:** 1" in md_out
    assert "not a compliance result" in md_out
    assert "Compliant" not in md_out
    assert "Level 2:" not in md_out
    assert "Level 3:" not in md_out


@pytest.mark.unit
def test_audit_output_sarif_delegates_to_baseline_with_test_marker(tmp_path, capsys):
    """CLI audit -o sarif delegates to baseline format_sarif and adds deterministic-test marker."""
    repo = tmp_path / "repo"
    repo.mkdir()

    exit_code = main(
        [
            "audit",
            "-f",
            "openssf-baseline",
            "--include",
            "OSPS-DO-01.01",
            "-o",
            "sarif",
            "--no-fail",
            str(repo),
        ]
    )
    assert exit_code == 0
    sarif_doc = json.loads(capsys.readouterr().out)
    assert sarif_doc["version"] == "2.1.0"
    run = sarif_doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "openssf-baseline"
    assert run["properties"]["run_mode"] == "deterministic-test"
    assert "compliance" not in run["properties"]
    assert run["results"][0]["ruleId"] == "OSPS-DO-01.01"
    assert "ospsLevel" in run["results"][0]["properties"]


@pytest.mark.unit
def test_audit_output_sarif_includes_location_only_for_real_file(tmp_path):
    """Generic SARIF includes locations only when evidence identifies a real file."""
    from darnit.tools.audit import format_results_sarif

    results = [
        {"id": "NO-FILE", "status": "FAIL", "details": "missing branch rule", "level": 1},
        {
            "id": "HAS-FILE",
            "status": "WARN",
            "details": "needs review",
            "level": 1,
            "evidence": {"found_file": str(tmp_path / "SECURITY.md")},
        },
    ]
    sarif_doc = json.loads(
        format_results_sarif(
            owner="org",
            repo="repo",
            results=results,
            summary={"FAIL": 1, "WARN": 1, "PASS": 0, "N/A": 0, "ERROR": 0, "PENDING": 0, "total": 2},
            compliance={},
            local_path=str(tmp_path),
            framework_name="sample",
        )
    )
    by_id = {entry["ruleId"]: entry for entry in sarif_doc["runs"][0]["results"]}
    assert "locations" not in by_id["NO-FILE"]
    assert by_id["HAS-FILE"]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "SECURITY.md"


@pytest.mark.unit
def test_builtin_audit_sarif_keeps_compliance(tmp_path):
    """MCP builtin_audit SARIF output preserves compliance status for real evaluations."""
    import asyncio

    from darnit.server.tools.builtin_audit import builtin_audit

    repo = tmp_path / "repo"
    repo.mkdir()
    sarif_doc = json.loads(
        asyncio.run(builtin_audit(local_path=str(repo), output_format="sarif", _framework_name="hello"))
    )
    assert sarif_doc["version"] == "2.1.0"
    props = sarif_doc["runs"][0]["properties"]
    assert "run_mode" not in props
    assert "compliance" in props
