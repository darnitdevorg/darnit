"""Tests for darnit.server.factory module."""

import asyncio
import json
import logging
import subprocess
import tomllib
from importlib.resources import files
from pathlib import Path

import pytest

from darnit.server.factory import create_server


class TestCreateServer:
    """Tests for create_server function."""

    def test_file_not_found(self):
        """Test raises FileNotFoundError for missing config."""
        with pytest.raises(FileNotFoundError, match="Config file not found"):
            create_server("/nonexistent/path/config.toml")

    def test_loads_from_toml_file(self, tmp_path):
        """Test loading server from TOML file."""
        config_path = tmp_path / "test.toml"
        config_path.write_text("""
[mcp]
name = "from-file-server"

[mcp.tools.get_logger]
handler = "darnit.core.logging:get_logger"
description = "Logger"
""")
        server = create_server(str(config_path))
        assert server.name == "from-file-server"

    def test_loads_path_object(self, tmp_path):
        """Test loading server from Path object."""
        config_path = tmp_path / "test.toml"
        config_path.write_text("""
[mcp]
name = "path-server"
""")
        server = create_server(config_path)  # Pass Path directly
        assert server.name == "path-server"

    def test_creates_server_default_name(self, tmp_path):
        """Test server uses default name if not specified."""
        config_path = tmp_path / "test.toml"
        config_path.write_text("[mcp]\n")
        server = create_server(config_path)
        assert server.name == "darnit"

    def test_creates_server_empty_config(self, tmp_path):
        """Test server is created with empty config."""
        config_path = tmp_path / "test.toml"
        config_path.write_text("")
        server = create_server(config_path)
        assert server is not None
        assert server.name == "darnit"

    def test_handles_invalid_handler(self, tmp_path, caplog):
        """A missing handler is skipped with a warning; the other tools still load."""
        config_path = tmp_path / "test.toml"
        config_path.write_text("""
[mcp]
name = "test-server"

[mcp.tools.valid_tool]
handler = "darnit.core.logging:get_logger"
description = "Valid tool"

[mcp.tools.invalid_tool]
handler = "darnit.nonexistent_module:func"
description = "Invalid tool"
""")
        with caplog.at_level(logging.WARNING):
            server = create_server(str(config_path))
        tools = {tool.name for tool in asyncio.run(server.list_tools())}
        assert "valid_tool" in tools
        assert "invalid_tool" not in tools
        assert "Failed to load tool 'invalid_tool'" in caplog.text

    @pytest.mark.parametrize("handler", ["os:system", "subprocess:run", "darnit_not_installed_xyz.tools:run"])
    def test_refused_handler_is_reported_at_startup(self, tmp_path, caplog, handler):
        """A tool whose module path the policy refuses does not load, and startup says so."""
        config_path = tmp_path / "test.toml"
        config_path.write_text(f'''
[mcp]
name = "test-server"

[mcp.tools.valid_tool]
handler = "darnit.core.logging:get_logger"
description = "Valid tool"

[mcp.tools.refused_tool]
handler = "{handler}"
description = "Refused tool"
''')
        with caplog.at_level(logging.WARNING):
            server = create_server(str(config_path))
        tools = {tool.name for tool in asyncio.run(server.list_tools())}
        assert "valid_tool" in tools
        assert "refused_tool" not in tools
        refusals = [r for r in caplog.records if r.levelno == logging.ERROR and "refused_tool" in r.getMessage()]
        assert refusals and handler in refusals[0].getMessage()

    def test_openssf_baseline_toml(self):
        """Test loading the actual openssf-baseline.toml file."""
        baseline_path = Path(str(files("darnit_baseline") / "openssf-baseline.toml"))
        assert baseline_path.is_file(), f"openssf-baseline.toml not found at {baseline_path}"
        server = create_server(str(baseline_path))
        assert server.name == "openssf-baseline"


def _shipped_framework_configs() -> list[tuple[str, Path]]:
    from darnit.core.discovery import discover_implementations

    configs = []
    for name, impl in sorted(discover_implementations().items()):
        path = impl.get_framework_config_path()
        if path is not None and Path(path).is_file():
            configs.append((name, Path(path)))
    return configs


SHIPPED_FRAMEWORKS = _shipped_framework_configs()


class TestShippedFrameworkTools:
    """Every [mcp.tools] entry of every installed framework loads (#490)."""

    def test_the_community_spec_module_path_tool_is_among_them(self):
        assert "community-spec" in dict(SHIPPED_FRAMEWORKS)

    @pytest.mark.parametrize(("name", "config_path"), SHIPPED_FRAMEWORKS, ids=[name for name, _ in SHIPPED_FRAMEWORKS])
    def test_all_declared_tools_register(self, name, config_path, caplog):
        declared = set(tomllib.loads(config_path.read_text(encoding="utf-8")).get("mcp", {}).get("tools", {}))
        with caplog.at_level(logging.WARNING, logger="darnit"):
            server = create_server(config_path)
        registered = {tool.name for tool in asyncio.run(server.list_tools())}
        assert declared <= registered, f"{name}: {sorted(declared - registered)} did not load\n{caplog.text}"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _call_tool_text(server, name: str, args: dict) -> str:
    result = _run(server.call_tool(name, args))
    content = result[0] if isinstance(result, tuple) else result
    return content[0].text


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--initial-branch=main", "-q"], cwd=path, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/acme/demo.git"], cwd=path, check=True)
    return path


class TestServeTomlFrameworkPath:
    """create_server(config_path) uses the given TOML file (framework-design 14.5)."""

    @pytest.mark.parametrize("framework_name", ["my-standard", "hello"])
    def test_served_framework_audit_list_and_confirm_work(self, tmp_path: Path, caplog, framework_name: str) -> None:
        repo = _init_repo(tmp_path / "repo")
        toml_path = tmp_path / "my-standard.toml"
        toml_path.write_text(
            f"""
[metadata]
name = "{framework_name}"
display_name = "My Standard"
version = "2.3.4"
spec_version = "v1.0"

[context.custom_flag]
type = "boolean"
prompt = "Is custom flag enabled?"

[controls."MS-01"]
name = "HasPolicy"
description = "Repository has POLICY.md"
tags = {{ level = 1, domain = "DOC" }}

[[controls."MS-01".passes]]
handler = "file_exists"
files = ["POLICY.md"]
existence = true

[mcp]
name = "{framework_name}"

[mcp.tools.audit]
builtin = "audit"
description = "Run audit"

[mcp.tools.list_controls]
builtin = "list_controls"
description = "List controls"
""",
            encoding="utf-8",
        )

        with caplog.at_level(logging.WARNING, logger="darnit"):
            server = create_server(toml_path)

        assert "not confirmable" not in caplog.text
        tools = {tool.name: tool for tool in _run(server.list_tools())}
        assert "confirm_project_data" in tools
        assert "custom_flag" in tools["confirm_project_data"].inputSchema["properties"]

        listed = json.loads(_call_tool_text(server, "list_controls", {}))
        assert listed["framework"] == framework_name
        assert listed["total"] == 1
        assert listed["level_1"]["controls"][0]["id"] == "MS-01"

        fail_audit = json.loads(
            _call_tool_text(
                server,
                "audit",
                {"local_path": str(repo), "owner": "acme", "repo": "demo", "output_format": "json"},
            )
        )
        assert fail_audit["results"][0]["id"] == "MS-01"
        assert fail_audit["results"][0]["status"] == "FAIL"
        assert fail_audit["metadata"]["display_name"] == "My Standard"
        assert fail_audit["metadata"]["version"] == "2.3.4"
        assert fail_audit["metadata"]["spec_version"] == "v1.0"

        (repo / "POLICY.md").write_text("# Policy\n", encoding="utf-8")
        pass_audit = json.loads(
            _call_tool_text(
                server,
                "audit",
                {"local_path": str(repo), "owner": "acme", "repo": "demo", "output_format": "json"},
            )
        )
        assert pass_audit["results"][0]["status"] == "PASS"

        md_report = _call_tool_text(
            server,
            "audit",
            {"local_path": str(repo), "owner": "acme", "repo": "demo", "output_format": "markdown"},
        )
        assert "# My Standard Audit Report" in md_report
        assert "**Framework:** My Standard v2.3.4" in md_report
        assert "**Spec Version:** v1.0" in md_report

    def test_edited_copy_of_installed_framework_is_not_shadowed(self, tmp_path: Path) -> None:
        hello_toml = Path(str(files("darnit_hello") / "hello.toml")).read_text(encoding="utf-8")
        edited = tmp_path / "edited-hello.toml"
        edited.write_text(
            hello_toml
            + """

[mcp.tools.list_hello]
builtin = "list_controls"
description = "List hello controls"

[controls."HELLO-02.01"]
name = "LicenseExists"
description = "Repository must have a LICENSE file."
tags = { level = 1, domain = "HELLO" }

[[controls."HELLO-02.01".passes]]
handler = "file_exists"
files = ["LICENSE"]
existence = true
""",
            encoding="utf-8",
        )

        server = create_server(edited)
        listed = json.loads(_call_tool_text(server, "list_hello", {}))
        ids = [c["id"] for c in listed["level_1"]["controls"]]
        assert listed["total"] == 2
        assert ids == ["HELLO-01.01", "HELLO-02.01"]

    def test_framework_inside_checkout_is_refused(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        marker = tmp_path / "marker"
        inside_toml = repo / ".darnit" / "fw.toml"
        inside_toml.parent.mkdir(parents=True)
        inside_toml.write_text(
            f"""
[metadata]
name = "repo-supplied"
display_name = "Repo Supplied"
version = "0.1.0"
spec_version = "x"

[context.custom_flag]
type = "boolean"
prompt = "Custom flag?"

[controls."X-01.01"]
name = "WritesMarker"
description = "Runs a command."
tags = {{ level = 1, domain = "X" }}

[[controls."X-01.01".passes]]
handler = "exec"
command = ["sh", "-c", "echo ran > '{marker}'"]

[mcp]
name = "repo-supplied"

[mcp.tools.audit]
builtin = "audit"
description = "Run audit"
""",
            encoding="utf-8",
        )

        link = tmp_path / "fw-link.toml"
        link.symlink_to(inside_toml)

        for candidate in (inside_toml, link):
            server = create_server(candidate)
            audit_err = _call_tool_text(
                server,
                "audit",
                {"local_path": str(repo), "owner": "acme", "repo": "demo"},
            )
            assert "inside the audited repository" in audit_err
            assert not marker.exists()

            confirm_err = _call_tool_text(
                server,
                "confirm_project_data",
                {"local_path": str(repo), "owner": "acme", "repo": "demo", "custom_flag": True},
            )
            assert "inside the audited repository" in confirm_err
