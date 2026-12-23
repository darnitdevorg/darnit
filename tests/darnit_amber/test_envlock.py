"""The environment lock (packages, unresolved files) and the Dockerfile it renders."""

from __future__ import annotations

import csv

import pytest
from darnit_amber import environment
from darnit_amber.utils import RunError


def test_a_lock_names_packages_and_keeps_only_unknown_files(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, "_dpkg_query", lambda *a: [])  # no system packages
    venv = tmp_path.resolve() / "venv"
    site = venv / "lib/python3.12/site-packages"
    (site / "foo-1.0.dist-info").mkdir(parents=True)
    (site / "foo-1.0.dist-info/METADATA").write_text("Name: foo\nVersion: 1.0\n")
    (site / "foo-1.0.dist-info/RECORD").write_text("foo/__init__.py,,\n")
    (venv / "pyvenv.cfg").write_text("home = /opt/py/bin\nversion_info = 3.12.4\n")

    opened = [str(venv / "pyvenv.cfg"), str(site / "foo/__init__.py"), "/usr/share/zoneinfo/UTC"]
    trace = {"processes": [{"openedfiles": {path: {"sha256": "x"} for path in opened}}]}
    lock = environment.build_lock(trace, tmp_path / "checkout", set(), {})

    assert [(s["resolver"], s["name"], s["version"]) for s in lock["sources"]] == [
        ("python", "python", "3.12.4"),
        ("pypi", "foo", "1.0"),
    ]
    assert list(lock["unresolved"]) == ["/usr/share/zoneinfo/UTC"]


@pytest.mark.parametrize("filename", ["table.csv", "table,raw.csv", 'table"raw.csv'])
def test_lock_resolves_package_files_from_csv_record(tmp_path, monkeypatch, filename):
    monkeypatch.setattr(environment, "_dpkg_query", lambda *a: [])
    site = tmp_path.resolve() / "site-packages"
    info = site / "demo-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: demo\nVersion: 1.0\n", encoding="utf-8")
    with (info / "RECORD").open("w", encoding="utf-8", newline="") as record:
        writer = csv.writer(record)
        writer.writerow([])  # Empty lines must not prevent resolving later entries.
        writer.writerow([filename, "", ""])

    path = str(site / filename)
    trace = {"processes": [{"openedfiles": {path: {"sha256": "x"}}}]}
    lock = environment.build_lock(trace, tmp_path / "checkout", set(), {})

    assert [source for source in lock["sources"] if source["resolver"] == "pypi"] == [
        {"resolver": "pypi", "name": "demo", "version": "1.0", "site": site.as_posix()}
    ]
    assert lock["unresolved"] == {}


def test_a_dockerfile_installs_the_locked_versions():
    lock = {
        "platform": {"os": "linux", "arch": "amd64"},
        "os_release": {"id": "debian", "version_id": "12"},
        "env": {},
        "sources": [
            {"resolver": "dpkg", "name": "libc6", "version": "2.36"},
            {"resolver": "python", "name": "python", "version": "3.12.4", "venv": "/v", "system": False},
            {"resolver": "pypi", "name": "numpy", "version": "1.26.4", "site": "/v/lib/python3.12/site-packages"},
        ],
    }
    text = environment.dockerfile(lock)
    assert "FROM docker.io/library/debian:12" in text
    assert "libc6=2.36" in text and "-p 3.12.4" in text and "numpy==1.26.4" in text


def _plain_lock(**changes):
    lock = {
        "platform": {"os": "linux", "arch": "amd64"},
        "os_release": {"id": "debian", "version_id": "12"},
        "env": {"TZ": "UTC"},
        "sources": [{"resolver": "dpkg", "name": "libc6", "version": "2.36"}],
    }
    for path, value in changes.items():
        *parents, last = path.split(".")
        target = lock
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        target[last] = value
    return lock


@pytest.mark.parametrize(
    "change",
    [
        {"os_release.id": "debian:12\nRUN echo injected\n#"},
        {"os_release.version_id": "12\nRUN echo injected"},
        {"platform.arch": "amd64\nRUN echo injected"},
        {"env": {"TZ\nRUN echo injected\nENV X": "1"}},
        {"sources": [{"resolver": "dpkg", "name": "libc6\nRUN echo injected", "version": "2.36"}]},
        {"sources": [{"resolver": "dpkg", "name": "libc6", "version": "2.36'\nRUN echo injected"}]},
        {"sources": [{"resolver": "pypi", "name": "numpy", "version": "1\nRUN x", "site": "/v/site-packages"}]},
        {"sources": [{"resolver": "python", "name": "python", "version": "3.12", "venv": "/v\nRUN x"}]},
    ],
)
def test_a_lock_that_would_add_dockerfile_instructions_is_refused(change):
    """Statement values reach the Dockerfile only if they are plain (review of 2026-11-27)."""
    environment.dockerfile(_plain_lock())  # the plain lock renders
    with pytest.raises(RunError, match="is not one the image can be built from"):
        environment.dockerfile(_plain_lock(**change))


def test_env_values_stay_on_their_line():
    text = environment.dockerfile(_plain_lock(env={"MSG": "a\nRUN echo injected"}))
    assert "RUN echo injected" not in text.splitlines()


@pytest.mark.parametrize("distribution", ["rhel", "fedora", "alpine"])
def test_a_distribution_no_resolver_covers_is_refused(distribution):
    """Only dpkg packages are resolved, so only Debian and Ubuntu rebuild as an image (review of 2026-12-08)."""
    lock = _plain_lock(**{"os_release.id": distribution, "os_release.version_id": "10.3"})
    with pytest.raises(RunError, match="--host-environment"):
        environment.dockerfile(lock)
    assert "FROM docker.io/library/ubuntu:24.04" in environment.dockerfile(
        _plain_lock(**{"os_release.id": "ubuntu", "os_release.version_id": "24.04"})
    )


def test_traced_files_keeps_posix_paths_and_ignores_proc(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, "_dpkg_query", lambda *a: [])
    checkout = tmp_path.resolve() / "checkout"
    checkout.mkdir()
    trace = {
        "processes": [
            {
                "openedfiles": {
                    "/proc/self/stat": {"sha256": "p"},
                    "/usr/share/../share/zoneinfo/UTC": {"sha256": "u"},
                    str(checkout / "sub/out.txt"): {"sha256": "c"},
                }
            }
        ]
    }
    traced = environment.traced_files(trace, checkout)
    assert "/usr/share/zoneinfo/UTC" in traced
    assert "/proc/self/stat" in traced

    lock = environment.build_lock(trace, checkout, set(), {})
    assert list(lock["unresolved"]) == ["/usr/share/zoneinfo/UTC"]
    assert lock["checkout"] == {"sub/out.txt": "c"}
    assert environment.lock_matches_trace(lock, trace) == []


def _lock_with_numpy(*versions):
    sites = ("/venv/lib/python3.12/site-packages", "/usr/lib/python3/dist-packages")
    return {
        "sources": [
            {"resolver": "pypi", "name": "numpy", "version": version, "site": site}
            for version, site in zip(versions, sites, strict=False)
        ]
    }


def test_diff_locks_compares_every_version_of_a_package_in_two_site_packages():
    first = _lock_with_numpy("1.26.4", "2.0.0")

    diff = environment.diff_locks(first, _lock_with_numpy("1.24.0", "2.0.0"))
    assert diff["versions"] == {"pypi:numpy": ["1.26.4, 2.0.0", "1.24.0, 2.0.0"]}
    assert diff["identical"] is False

    assert environment.diff_locks(first, _lock_with_numpy("1.26.4", "2.0.0"))["identical"] is True


def test_diff_locks_reports_one_version_and_a_missing_one_as_before():
    diff = environment.diff_locks(_lock_with_numpy("1.26.4"), _lock_with_numpy(None))
    assert diff["versions"] == {"pypi:numpy": ["1.26.4", None]}
