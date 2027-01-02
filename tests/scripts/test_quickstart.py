"""Offline regression tests for scripts/quickstart.sh (#1527)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest_helpers import write_stand_in_tool

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "quickstart.sh"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(
        os.name == "nt" or shutil.which("bash") is None,
        reason="quickstart.sh requires POSIX bash and symlinks",
    ),
]


def _make_fake_darnit(checkout: Path) -> Path:
    """Create a minimal checkout layout with an executable darnit stub."""
    (checkout / "packages" / "darnit").mkdir(parents=True, exist_ok=True)
    bin_dir = checkout / ".venv" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    return write_stand_in_tool(bin_dir, "darnit", stdout="darnit 0.0.0-test\n")


def _make_env(
    tmp_path: Path, *, bindir: Path | str | None = None, extra: dict[str, str] | None = None
) -> tuple[dict[str, str], Path]:
    """Build an isolated environment with fake git and uv on PATH."""
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir(exist_ok=True)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    default_bin = bindir if bindir is not None else home / ".local" / "bin"

    git_script = r"""
if [ "${1:-}" = "clone" ]; then
  shift
  while [ $# -gt 0 ]; do
    case "$1" in
      --) shift; break ;;
      --depth) shift 2 ;;
      *) break ;;
    esac
  done
  dest="${2:-}"
  mkdir -p -- "$dest/packages/darnit" "$dest/.venv/bin"
  cat > "$dest/.venv/bin/darnit" <<'EOF'
#!/bin/sh
echo "darnit 0.0.0-test"
EOF
  chmod 0755 -- "$dest/.venv/bin/darnit"
  exit 0
fi
exit 0
"""
    write_stand_in_tool(tools_dir, "git", script=git_script)
    write_stand_in_tool(tools_dir, "uv")

    env = {
        "HOME": str(home),
        "XDG_BIN_HOME": str(default_bin),
        "PATH": f"{tools_dir}:/usr/bin:/bin",
    }
    if extra:
        env.update(extra)
    return env, Path(default_bin)


def _run_standalone(
    tmp_path: Path,
    workdir: Path,
    args: list[str],
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Copy quickstart.sh outside the checkout and execute it from workdir."""
    standalone_dir = tmp_path / "standalone"
    standalone_dir.mkdir(exist_ok=True)
    standalone = standalone_dir / "quickstart.sh"
    shutil.copy2(SCRIPT_PATH, standalone)
    standalone.chmod(0o755)
    return subprocess.run(
        ["bash", str(standalone), "--no-mcp", *args],
        cwd=workdir,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        start_new_session=True,
        check=False,
    )


def test_relative_dir_creates_working_absolute_symlink(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    other_dir = tmp_path / "elsewhere"
    workdir.mkdir()
    other_dir.mkdir()
    env, bindir = _make_env(tmp_path)

    res = _run_standalone(tmp_path, workdir, ["--dir", "./darnit-src"], env)
    assert res.returncode == 0, res.stderr

    link = bindir / "darnit"
    assert link.is_symlink()
    target = os.readlink(link)
    expected = (workdir / "darnit-src" / ".venv" / "bin" / "darnit").resolve()
    assert os.path.isabs(target)
    assert Path(target).resolve() == expected

    for cwd in (bindir, other_dir):
        run = subprocess.run([str(link), "--version"], cwd=cwd, capture_output=True, text=True, check=False)
        assert run.returncode == 0, run.stderr
        assert run.stdout.strip() == "darnit 0.0.0-test"

    # Re-running against the existing checkout stays clean with no link warning.
    rerun = _run_standalone(tmp_path, workdir, ["--dir", "./darnit-src"], env)
    assert rerun.returncode == 0, rerun.stderr
    assert "already exists" not in rerun.stderr
    assert "broken symlink" not in rerun.stderr
    assert "relative target" not in rerun.stderr


def test_relative_darnit_home_env_var_creates_working_absolute_symlink(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    env, bindir = _make_env(tmp_path, extra={"DARNIT_HOME": "./env-darnit"})

    res = _run_standalone(tmp_path, workdir, [], env)
    assert res.returncode == 0, res.stderr

    link = bindir / "darnit"
    target = os.readlink(link)
    expected = (workdir / "env-darnit" / ".venv" / "bin" / "darnit").resolve()
    assert os.path.isabs(target)
    assert Path(target).resolve() == expected
    assert (
        subprocess.run([str(link), "--version"], cwd=bindir, capture_output=True, text=True, check=False).returncode
        == 0
    )


@pytest.mark.parametrize(
    ("raw_dir", "rel_name"),
    [
        ("./darnit-src/", "darnit-src"),
        ("./my darnit", "my darnit"),
        ("../sibling-darnit", "../sibling-darnit"),
        ("-darnit", "-darnit"),
    ],
)
def test_relative_dir_edge_cases(tmp_path: Path, raw_dir: str, rel_name: str) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    env, bindir = _make_env(tmp_path)

    res = _run_standalone(tmp_path, workdir, ["--dir", raw_dir], env)
    assert res.returncode == 0, res.stderr

    link = bindir / "darnit"
    target = os.readlink(link)
    expected = (workdir / rel_name / ".venv" / "bin" / "darnit").resolve()
    assert os.path.isabs(target)
    assert Path(target).resolve() == expected
    assert (
        subprocess.run([str(link), "--version"], cwd=bindir, capture_output=True, text=True, check=False).returncode
        == 0
    )


def test_cdpath_does_not_redirect_relative_dir(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    decoy = tmp_path / "decoy"
    workdir.mkdir()
    _make_fake_darnit(decoy / "darnit-src")
    env, bindir = _make_env(tmp_path, extra={"CDPATH": str(decoy)})

    res = _run_standalone(tmp_path, workdir, ["--dir", "darnit-src"], env)
    assert res.returncode == 0, res.stderr

    link = bindir / "darnit"
    expected = (workdir / "darnit-src" / ".venv" / "bin" / "darnit").resolve()
    assert Path(os.readlink(link)).resolve() == expected


def test_empty_dir_flag_is_rejected(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    env, _ = _make_env(tmp_path)

    res = _run_standalone(tmp_path, workdir, ["--dir", ""], env)
    assert res.returncode != 0
    assert "--dir needs a path" in res.stderr


def test_existing_broken_symlink_is_preserved_with_warning(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    env, bindir = _make_env(tmp_path)
    bindir.mkdir(parents=True, exist_ok=True)
    link = bindir / "darnit"
    os.symlink("./darnit-src/.venv/bin/darnit", link)

    res = _run_standalone(tmp_path, workdir, ["--dir", "./darnit-src"], env)
    assert res.returncode == 0, res.stderr
    assert os.readlink(link) == "./darnit-src/.venv/bin/darnit"
    assert "broken symlink" in res.stderr
    assert "./darnit-src/.venv/bin/darnit" in res.stderr


def test_existing_foreign_symlink_is_preserved_with_warning(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    env, bindir = _make_env(tmp_path)
    bindir.mkdir(parents=True, exist_ok=True)
    foreign_dir = tmp_path / "foreign"
    foreign_dir.mkdir()
    foreign = write_stand_in_tool(foreign_dir, "darnit", stdout="foreign\n")
    link = bindir / "darnit"
    os.symlink(str(foreign), link)

    res = _run_standalone(tmp_path, workdir, ["--dir", "./darnit-src"], env)
    assert res.returncode == 0, res.stderr
    assert os.readlink(link) == str(foreign)
    assert "already exists and was left alone" in res.stderr


def test_relative_symlink_even_when_bindir_equals_cwd_warns(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    _make_fake_darnit(workdir / "darnit-src")
    link = workdir / "darnit"
    os.symlink("./darnit-src/.venv/bin/darnit", link)
    env, _ = _make_env(tmp_path, bindir=workdir)

    res = _run_standalone(tmp_path, workdir, ["--dir", "./darnit-src"], env)
    assert res.returncode == 0, res.stderr
    assert "relative target" in res.stderr


def test_existing_absolute_alias_symlink_accepted(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    workdir.mkdir()
    _make_fake_darnit(workdir / "darnit-src")
    alias = tmp_path / "alias-work"
    os.symlink(str(workdir), alias)
    env, bindir = _make_env(tmp_path)
    bindir.mkdir(parents=True, exist_ok=True)
    link = bindir / "darnit"
    os.symlink(str(alias / "darnit-src" / ".venv" / "bin" / "darnit"), link)

    res = _run_standalone(tmp_path, workdir, ["--dir", "./darnit-src"], env)
    assert res.returncode == 0, res.stderr
    assert "already exists" not in res.stderr
    assert "broken symlink" not in res.stderr
    assert "relative target" not in res.stderr


@pytest.mark.parametrize("raw_bindir", ["./local-bin", "./local-bin///", "../rel-bin"])
def test_relative_xdg_bin_home_with_relative_dir(tmp_path: Path, raw_bindir: str) -> None:
    workdir = tmp_path / "work"
    other_dir = tmp_path / "elsewhere"
    workdir.mkdir()
    other_dir.mkdir()
    env, _ = _make_env(tmp_path, bindir=raw_bindir)

    res = _run_standalone(tmp_path, workdir, ["--dir", "./darnit-src"], env)
    assert res.returncode == 0, res.stderr
    path_lines = [line for line in res.stderr.splitlines() if "is not on your PATH" in line]
    assert path_lines
    assert all("//" not in line and "/../" not in line for line in path_lines)

    link = (workdir / raw_bindir).resolve() / "darnit"
    assert link.is_symlink()
    target = os.readlink(link)
    expected = (workdir / "darnit-src" / ".venv" / "bin" / "darnit").resolve()
    assert os.path.isabs(target)
    assert Path(target).resolve() == expected
    run = subprocess.run([str(link), "--version"], cwd=other_dir, capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "darnit 0.0.0-test"


def test_inside_checkout_creates_working_absolute_symlink(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    scripts_dir = checkout / "scripts"
    scripts_dir.mkdir(parents=True)
    _make_fake_darnit(checkout)
    script = scripts_dir / "quickstart.sh"
    shutil.copy2(SCRIPT_PATH, script)
    script.chmod(0o755)
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()
    env, bindir = _make_env(tmp_path)

    res = subprocess.run(
        ["bash", "./scripts/quickstart.sh", "--no-mcp"],
        cwd=checkout,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        start_new_session=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    link = bindir / "darnit"
    target = os.readlink(link)
    assert os.path.isabs(target)
    assert Path(target).resolve() == (checkout / ".venv" / "bin" / "darnit").resolve()
    run = subprocess.run([str(link), "--version"], cwd=other_dir, capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "darnit 0.0.0-test"
