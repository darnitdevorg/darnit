
import os

import pytest

from darnit.config.merger import load_framework_config


def test_load_framework_config_absolute_path_template(tmp_path):
    abs_template = (tmp_path / "abs_template").resolve().as_posix()
    config_file = tmp_path / "framework.toml"
    config_file.write_text(f"""
[metadata]
name = "test"
display_name = "Test"
version = "1.0"
spec_version = "1.0"

[templates.abs_tmpl]
file = "{abs_template}"
""")

    with pytest.raises(ValueError, match="specifies absolute path"):
        load_framework_config(config_file)

def test_load_framework_config_path_traversal(tmp_path):
    config_file = tmp_path / "pkg" / "framework.toml"
    config_file.parent.mkdir()

    config_file.write_text("""
[metadata]
name = "test"
display_name = "Test"
version = "1.0"
spec_version = "1.0"

[templates.escape]
file = "../../../outside.tmpl"
""")

    with pytest.raises(ValueError, match="outside framework directory"):
        load_framework_config(config_file)


_NAMED_FRAMEWORK = """
[metadata]
name = "{name}"
display_name = "Test"
version = "1.0"
spec_version = "1.0"
"""


def test_load_framework_config_rereads_a_rewrite_with_the_same_mtime(tmp_path):
    """A rewrite is picked up even when the file keeps its mtime and size."""
    config_file = tmp_path / "framework.toml"
    config_file.write_text(_NAMED_FRAMEWORK.format(name="alpha"))
    stat = config_file.stat()
    assert load_framework_config(config_file).metadata.name == "alpha"

    config_file.write_text(_NAMED_FRAMEWORK.format(name="bravo"))
    os.utime(config_file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert config_file.stat().st_size == stat.st_size

    assert load_framework_config(config_file).metadata.name == "bravo"


def test_load_framework_config_caches_an_unchanged_file(tmp_path):
    config_file = tmp_path / "framework.toml"
    config_file.write_text(_NAMED_FRAMEWORK.format(name="alpha"))

    assert load_framework_config(config_file) is load_framework_config(config_file)


def test_load_framework_config_rejects_directory(tmp_path):
    framework_dir = tmp_path / "framework_dir"
    framework_dir.mkdir()

    with pytest.raises(ValueError, match="directory"):
        load_framework_config(framework_dir)


@pytest.mark.parametrize("other_file", ["templates/notice.md", "readme.md"])
def test_cached_framework_rechecks_missing_template(tmp_path, other_file):
    config_file = tmp_path / "framework.toml"
    config_file.write_text(
        _NAMED_FRAMEWORK.format(name="alpha")
        + '\n[templates.readme]\nfile = "templates/readme.md"\n'
        + f'\n[templates.other]\nfile = "{other_file}"\n'
    )
    (tmp_path / "templates").mkdir()
    (tmp_path / other_file).touch()
    template = tmp_path / "templates" / "readme.md"
    template.write_text("hello")
    config = load_framework_config(config_file)

    template.unlink()
    with pytest.raises(FileNotFoundError, match=r"readme\.md"):
        load_framework_config(config_file)

    template.touch()
    assert load_framework_config(config_file) is config
