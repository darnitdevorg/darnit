"""Regression coverage for comment-preserving OpenCode installation (#1048)."""

import copy

import pytest

from darnit.cli import _install_opencode_mcp_config, _loads_jsonc, main

ENTRY = {"command": "darnit", "args": ["serve"]}
EXPECTED = {"type": "local", "command": ["darnit", "serve"]}


@pytest.mark.parametrize(
    "original",
    [
        "{}",
        "{/* root comment */}",
        '{"mcp": {/* empty mcp */}}',
        '{"mcp": {"servers": {/* empty servers */}}}',
        '{"model": "example", /* trailing comma */}',
        '{"mcp": {"servers": {"other": {"command": ["a", "b",]},}}}',
        '{"mcp": {"servers": {"other": {}}}}',
        '{"mcp": {"servers": {"other": {} // trailing line comment\n}}}',
        '{"mcp": {"servers": {"other": {}, // trailing comma comment\n}}}',
        '{"mcp": {"servers": {"darnit": {"command": ["old"]}, "other": {}}}}',
        '{"mcp": {"darnit": {/* legacy comment */ "command": ["old"]}, "servers": {}}}',
        '{"mcp": {"servers": {}, /* before legacy */ "darnit": {}}}',
        '{"mcp": {"darnit": {} /* after legacy */}}',
        '{"mcp": {"darnit": {}, /* legacy trailing comma */}}',
        '{"mcp": {"darnit": {}, "servers": {"darnit": {}, "other": {}}}}',
        '// "mcp": {"servers": {}}\n{"text": "https://example.com/{servers}/*x*/", '
        '"nested": {"mcp": {"servers": {"darnit": "unrelated"}}}, '
        '"escaped": "a\\"b", "mcp": {"servers": {}}}',
        '{\r\n\t"mcp": {\r\n\t\t"servers": { // Windows newline\r\n\t\t}\r\n\t}\r\n}\r\n',
    ],
)
def test_preserves_settings_and_comments(tmp_path, original):
    path = tmp_path / "opencode.jsonc"
    path.write_bytes(original.encode())
    expected = copy.deepcopy(_loads_jsonc(original))
    mcp = expected.setdefault("mcp", {})
    mcp.pop("darnit", None)
    mcp.setdefault("servers", {})["darnit"] = EXPECTED

    assert _install_opencode_mcp_config(path, ENTRY, force=True)
    updated = path.read_bytes().decode()
    assert _loads_jsonc(updated) == expected
    assert path.with_suffix(".jsonc.bak").read_bytes() == original.encode()
    # All comment tokens must survive, including those in a removed legacy entry.
    from darnit.cli import _JSONC_COMMENT_RE

    for match in _JSONC_COMMENT_RE.finditer(original):
        if match.group().startswith(("//", "/*")):
            assert match.group() in updated
    if "\r\n" in original:
        assert "\n" not in updated.replace("\r\n", "")

    assert _install_opencode_mcp_config(path, ENTRY, force=True)
    assert path.read_bytes().decode() == updated
    assert path.with_suffix(".jsonc.bak").read_bytes().decode() == updated


def test_issue_1048_cli_reproduction(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = tmp_path / "opencode" / "opencode.jsonc"
    path.parent.mkdir()
    original = """{
  "mcp": {
    "servers": {
      // Keep staging disabled until release.
      // "staging": {"type":"remote","url":"https://staging.example/mcp"},
      "local-docs": {"type":"local","command":["docs-server"]}
    }
  }
}
"""
    path.write_text(original)
    for flags in ([], ["--force"]):
        assert main(["install", "--client", "opencode", "--mcp-only", *flags]) == 0
        updated = path.read_text()
        assert "// Keep staging disabled until release." in updated
        assert '// "staging": {"type":"remote","url":"https://staging.example/mcp"},' in updated
        data = _loads_jsonc(updated)
        assert data["mcp"]["servers"]["local-docs"] == {"type": "local", "command": ["docs-server"]}
        assert data["mcp"]["servers"]["darnit"]["type"] == "local"
        assert "staging" not in data["mcp"]["servers"]
        assert "// Keep staging disabled until release." in path.with_suffix(".jsonc.bak").read_text()
    assert not (path.parent / "opencode.json").exists()
    assert not (path.parent / "skills").exists()


@pytest.mark.parametrize(
    "original",
    [
        '{"mcp":',
        "[]",
        '{"mcp": []}',
        '{"mcp": {"servers": null}}',
        '{"mcp": {}, "mcp": {}}',
        '{"mcp": {"servers": {}, "servers": {}}}',
        '{"mcp": {"servers": {"darnit": {}, "darnit": {}}}}',
    ],
)
def test_invalid_or_ambiguous_input_leaves_file_and_backup_untouched(tmp_path, original):
    path = tmp_path / "opencode.jsonc"
    path.write_text(original)
    backup = path.with_suffix(".jsonc.bak")
    backup.write_text("previous backup")
    assert not _install_opencode_mcp_config(path, ENTRY, force=True)
    assert path.read_text() == original
    assert backup.read_text() == "previous backup"


@pytest.mark.parametrize("response", ["n", "", "y"])
def test_overwrite_confirmation(tmp_path, monkeypatch, response):
    path = tmp_path / "opencode.jsonc"
    original = '{/* keep */ "mcp": {"servers": {"darnit": {"command": ["old"]}}}}'
    path.write_text(original)
    monkeypatch.setattr("builtins.input", lambda _: response)
    assert _install_opencode_mcp_config(path, ENTRY, force=False) == (response == "y")
    if response != "y":
        assert path.read_text() == original
        assert not path.with_suffix(".jsonc.bak").exists()
    else:
        assert "/* keep */" in path.read_text()
        assert _loads_jsonc(path.read_text())["mcp"]["servers"]["darnit"] == EXPECTED


def test_rejects_edit_that_changes_unrelated_settings(tmp_path, monkeypatch):
    path = tmp_path / "opencode.jsonc"
    original = '{/* retain */ "model": "original"}'
    path.write_text(original)
    backup = path.with_suffix(".jsonc.bak")
    backup.write_text("previous backup")
    monkeypatch.setattr("darnit._jsonc.replace_opencode_entry", lambda *_: '{"model": "changed"}')

    assert not _install_opencode_mcp_config(path, ENTRY, force=True)
    assert path.read_text() == original
    assert backup.read_text() == "previous backup"
