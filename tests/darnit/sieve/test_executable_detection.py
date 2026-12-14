"""Tests for case-insensitive executable globbing and magic-byte detection (Issue #1131)."""

import stat
from darnit.sieve.builtin_handlers import regex_handler
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus


def _ctx(tmp_path) -> HandlerContext:
    return HandlerContext(local_path=str(tmp_path))


def test_detects_extensionless_elf_binary(tmp_path):
    binary = tmp_path / "tool"
    binary.write_bytes(b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 16)
    res = regex_handler(
        {"exclude_files": ["**/*.exe", "**/*.dll", "**/*.so"], "case_insensitive": True, "detect_magic_executables": True},
        _ctx(tmp_path),
    )
    assert res.status == HandlerResultStatus.FAIL
    assert "tool" in res.evidence["found_files"]


def test_detects_macho_and_pe_magic_binaries(tmp_path):
    macho = tmp_path / "bin" / "mac_app"
    macho.parent.mkdir()
    macho.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 16)

    pe = tmp_path / "win_bin"
    pe.write_bytes(b"MZ" + b"\x00" * 16)

    res = regex_handler(
        {"exclude_files": ["**/*.exe"], "case_insensitive": True, "detect_magic_executables": True},
        _ctx(tmp_path),
    )
    assert res.status == HandlerResultStatus.FAIL
    found = set(res.evidence["found_files"])
    assert "bin/mac_app" in found
    assert "win_bin" in found


def test_detects_uppercase_extension_case_insensitively(tmp_path):
    exe = tmp_path / "SETUP.EXE"
    exe.write_bytes(b"not-pe-header")
    res = regex_handler(
        {"exclude_files": ["**/*.exe", "**/*.dll"], "case_insensitive": True, "detect_magic_executables": True},
        _ctx(tmp_path),
    )
    assert res.status == HandlerResultStatus.FAIL
    assert "SETUP.EXE" in res.evidence["found_files"]


def test_allows_executable_shell_scripts_and_source_files(tmp_path):
    script = tmp_path / "build.sh"
    script.write_text("#!/usr/bin/env bash\necho hello\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)

    py_file = tmp_path / "app.py"
    py_file.write_text("print('hello')\n")

    res = regex_handler(
        {"exclude_files": ["**/*.exe", "**/*.dll", "**/*.so"], "case_insensitive": True, "detect_magic_executables": True},
        _ctx(tmp_path),
    )
    assert res.status == HandlerResultStatus.PASS
