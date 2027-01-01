"""`darnit-amber describe`: the paper descriptor and paragraph come from the run's statement alone (#1522)."""

from __future__ import annotations

import json

import pytest
from darnit_amber import cli
from darnit_amber.describe import DESCRIPTOR_TYPE, describe, describe_run, render_markdown

from .test_amber_runs import amber  # noqa: F401 - the fixture: a repository, a fake witness, one key-signed run

STATEMENT = {
    "_type": "https://in-toto.io/Statement/v1",
    "subject": [{"name": "github.com/x/y", "digest": {"gitCommit": "a" * 40}}],
    "predicateType": "https://darnit.dev/amber/run/v1",
    "predicate": {
        "started_at": "2026-12-31T10:00:00+00:00",
        "command": "python train.py --seed 1",
        "runner": [
            "docker",
            "run",
            "--rm",
            "-i",
            "--platform",
            "linux/amd64",
            "-v",
            "/s:/y",
            "-w",
            "/y",
            "python@sha256:" + "b" * 64,
        ],
        "exit_code": 0,
        "outputs": {"results/acc.json": "c" * 64, "results/model.bin": None},
        "environment": {
            "platform": {"os": "linux", "arch": "amd64"},
            "os_release": {"id": "debian", "version_id": "12"},
            "container": True,
            "env": {"PYTHONHASHSEED": "0"},
            "sources": [
                {"resolver": "python", "name": "python", "version": "3.12.4", "venv": "/y/.venv", "system": False},
                {"resolver": "pypi", "name": "numpy", "version": "2.1.0", "site": "/y/.venv/lib"},
                {"resolver": "pypi", "name": "torch", "version": "2.5.1", "site": "/y/.venv/lib"},
                {"resolver": "dpkg", "name": "libc6", "version": "2.36-9"},
            ],
            "unresolved": {"/usr/share/zoneinfo/UTC": "d" * 64},
            "checkout": {"train.py": "e" * 64},
        },
        "witness": {"payload_sha256": "f" * 64},
        "signing": {"method": "sigstore", "identity": "r@example.org", "issuer": "https://github.com/login/oauth"},
        "claims": None,
        "reruns": None,
    },
}


def test_descriptor_copies_the_statement() -> None:
    d = describe_run("1" * 64, STATEMENT)
    assert d["descriptor_type"] == DESCRIPTOR_TYPE
    assert d["artifact"] == {"name": "github.com/x/y", "digest": {"gitCommit": "a" * 40}}
    assert d["procedure"]["container"] == {
        "runtime": "docker",
        "image": "python@sha256:" + "b" * 64,
        "platform": "linux/amd64",
    }
    assert d["procedure"]["rerun"] == "darnit-amber rerun " + "1" * 64
    env = d["environment"]
    assert env["os"] == {"platform": "linux", "arch": "amd64", "distribution": "debian", "version": "12"}
    assert env["runtimes"] == [{"name": "python", "version": "3.12.4", "venv": "/y/.venv", "system": False}]
    assert [p["name"] for p in env["packages"]["pypi"]] == ["numpy", "torch"]
    assert env["packages"]["dpkg"] == [{"name": "libc6", "version": "2.36-9"}]
    assert env["unresolved_files"] == 1 and env["variables"] == {"PYTHONHASHSEED": "0"}
    assert d["results"] == [
        {"path": "results/acc.json", "sha256": "c" * 64},
        {"path": "results/model.bin", "sha256": None},
    ]
    assert d["run"]["signer"] == {
        "method": "sigstore",
        "identity": "r@example.org",
        "issuer": "https://github.com/login/oauth",
    }


def test_paragraph_states_facts_and_what_is_missing() -> None:
    text = render_markdown(describe_run("1" * 64, STATEMENT))
    assert text.startswith("## Artifact and reproduction\n")
    assert "`python train.py --seed 1`, run in the container image `python@sha256:" in text
    assert "debian 12, amd64 (in a container)" in text
    assert "numpy==2.1.0, torch==2.5.1" in text
    assert "`results/model.bin` (not produced)" in text
    assert "signed by r@example.org" in text
    assert "darnit-amber rerun " + "1" * 64 in text
    assert "Not recorded:** hardware" in text


def test_untraced_run_says_the_environment_is_not_recorded() -> None:
    statement = json.loads(json.dumps(STATEMENT))
    statement["predicate"]["environment"] = None
    statement["predicate"]["runner"] = []
    statement["predicate"]["signing"] = {"method": "key", "key_fingerprint": "sha256:abc"}
    d = describe_run("2" * 64, statement)
    assert d["environment"]["recorded"] is False and d["procedure"]["container"] is None
    text = render_markdown(d)
    assert "run on the host" in text
    assert "Environment:** not recorded" in text
    assert "signed by key sha256:abc" in text


def test_describe_reads_a_stored_run_and_writes_next_to_it(amber) -> None:  # noqa: F811
    descriptor, text = describe(amber["bundle"], amber["id"], write=True)
    run_dir = amber["bundle"] / "runs" / amber["id"]
    assert json.loads((run_dir / "paper.json").read_text()) == descriptor
    assert (run_dir / "paper.md").read_text() == text
    assert descriptor["run"]["id"] == amber["id"]
    assert descriptor["results"][0]["path"] == "results/out.txt"
    assert "`sh exp.sh`" in text


def test_cli_describe_prints_the_paragraph_and_the_json(amber, capsys) -> None:  # noqa: F811
    assert cli.main(["describe", "--bundle", str(amber["bundle"])]) == 0
    out = capsys.readouterr().out
    assert out.startswith("## Artifact and reproduction")
    assert cli.main(["describe", amber["id"], "--bundle", str(amber["bundle"]), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["descriptor_type"] == DESCRIPTOR_TYPE
    assert not (amber["bundle"] / "runs" / amber["id"] / "paper.md").exists()


def test_cli_describe_unknown_run_fails(amber, capsys) -> None:  # noqa: F811
    assert cli.main(["describe", "0" * 64, "--bundle", str(amber["bundle"])]) == 1
    assert "no run" in capsys.readouterr().err


@pytest.mark.parametrize("runner", [[], ["sh"], ["docker", "exec", "x"]])
def test_non_run_runner_means_host(runner) -> None:
    statement = json.loads(json.dumps(STATEMENT))
    statement["predicate"]["runner"] = runner
    assert describe_run("3" * 64, statement)["procedure"]["container"] is None
