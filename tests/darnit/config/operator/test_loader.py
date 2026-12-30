"""Operator configuration loading (feature 040, T012; contracts/operator-config.md)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from darnit.config.operator import loader
from darnit.config.operator.loader import BUILTIN_DEFAULTS, OperatorConfigError, load_operator_config

GOOD = 'schema_version = 1\n[trust]\nrepos = ["github.com/example/project"]\n'


@pytest.fixture
def config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".config" / "darnit").mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(loader, "user_config_dir", lambda: home / ".config" / "darnit")
    for var in ("GITHUB_ACTIONS", "GITLAB_CI"):
        monkeypatch.delenv(var, raising=False)
    return home / ".config" / "darnit"

def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    path.chmod(0o600)
    return path


@pytest.mark.unit
def test_default_location_is_used(config_home: Path) -> None:
    path = _write(config_home / "config.toml", GOOD)
    loaded = load_operator_config()
    assert loaded.source == str(path.resolve())
    assert loaded.digest == hashlib.sha256(GOOD.encode()).hexdigest()
    assert loaded.config.trust.repos == ["github.com/example/project"]


@pytest.mark.unit
def test_explicit_path_overrides_default(config_home: Path, tmp_path: Path) -> None:
    _write(config_home / "config.toml", GOOD)
    other = _write(tmp_path / "elsewhere" / "op.toml", "schema_version = 1\n")
    loaded = load_operator_config(other)
    assert loaded.source == str(other.resolve())
    assert loaded.config.trust.repos == []


@pytest.mark.unit
def test_missing_default_file_uses_builtin_defaults(config_home: Path) -> None:
    loaded = load_operator_config()
    assert loaded.source == BUILTIN_DEFAULTS
    assert loaded.digest is None
    assert loaded.config.schema_version == 1
    assert str(config_home / "config.toml") in loaded.searched


@pytest.mark.unit
def test_missing_explicit_path_is_an_error(config_home: Path, tmp_path: Path) -> None:
    with pytest.raises(OperatorConfigError, match="not found"):
        load_operator_config(tmp_path / "nope.toml")


@pytest.mark.unit
def test_explicit_directory_path_is_an_error(config_home: Path, tmp_path: Path) -> None:
    directory = tmp_path / "config-directory"
    directory.mkdir()

    with pytest.raises(OperatorConfigError, match="is a directory, not a file"):
        load_operator_config(directory)


@pytest.mark.unit
def test_validation_error_names_file_and_dotted_key(config_home: Path) -> None:
    path = _write(config_home / "config.toml", 'schema_version = 1\n[trust]\nrepo = ["x"]\n')
    with pytest.raises(OperatorConfigError) as exc:
        load_operator_config()
    assert str(path) in str(exc.value)
    assert "trust.repo" in str(exc.value)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["0", '"60"'])
def test_invalid_cache_ttl_names_file_and_dotted_key(config_home: Path, value: str) -> None:
    path = _write(config_home / "config.toml", f"schema_version = 1\n[cache]\nttl_seconds = {value}\n")
    with pytest.raises(OperatorConfigError) as exc:
        load_operator_config()
    assert str(path) in str(exc.value)
    assert "cache.ttl_seconds" in str(exc.value)


@pytest.mark.unit
def test_invalid_toml_is_an_error(config_home: Path) -> None:
    _write(config_home / "config.toml", "schema_version = \n")
    with pytest.raises(OperatorConfigError):
        load_operator_config()


@pytest.mark.unit
def test_environment_cannot_grant_trust(config_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-008: no environment variable changes what is trusted."""
    for var in ("DARNIT_TRUST_REPO_CONFIG", "DARNIT_TRUSTED_REPOS", "DARNIT_CONFIG"):
        monkeypatch.setenv(var, "1")
    loaded = load_operator_config()
    assert loaded.source == BUILTIN_DEFAULTS
    assert loaded.config.trust.repos == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "setting",
    ["allow_unsigned = false", "allow_unsigned = true", 'trusted_publishers = ["https://example.org/publisher"]'],
)
def test_removed_plugin_signature_settings_fail_loading(config_home: Path, setting: str) -> None:
    """darnit never verified plugin signatures; a setting that claims it does is refused (framework-design 6.6)."""
    key = setting.split(" ")[0]
    path = _write(config_home / "config.toml", f'schema_version = 1\n[plugins]\nallowed = ["hello"]\n{setting}\n')

    with pytest.raises(OperatorConfigError) as exc:
        load_operator_config(path)

    message = str(exc.value)
    assert str(path) in message
    assert f"plugins.{key} was removed" in message
    assert "does not verify plugin signatures" in message
    assert "plugins.allowed" in message
