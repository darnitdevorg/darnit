"""Pending questions use real audit results and the stored cache."""

import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from darnit.core.utils import RecordedGhApi, set_gh_api_responder
from darnit.tools.audit import _full_audit_cache_location, read_full_audit_cache
from darnit_baseline.tools import (
    audit_openssf_baseline,
    confirm_project_data,
    get_pending_data,
    remediate_audit_findings,
)

TARGET = "github.com/integration/project"
LICENSE_CONTROLS = ["OSPS-LE-02.01", "OSPS-LE-03.01"]


def pending_keys(repo):
    response = get_pending_data(
        local_path=str(repo),
        owner="integration",
        repo="project",
        control_ids=LICENSE_CONTROLS,
        limit=0,
    )
    data = json.loads(response.split("\n---\n", 1)[-1])
    assert data["status"] != "error", data
    return {question["key"] for question in data["questions"]}


@pytest.mark.parametrize(
    ("ttl_seconds", "age", "hit"),
    [(1, 60, False), (60, 60, True), (60, 61, False), (7200, 3601, True),
     (None, 3600, True), (None, 3601, False)],
)
@pytest.mark.parametrize("configured_store", [False, True])
def test_retained_question_audit_respects_operator_ttl(
    temp_git_repo, tmp_path, monkeypatch, ttl_seconds, age, hit, configured_store,
):
    from darnit.config.operator.loader import resolve_operator_config, set_launch_options
    from darnit.core.audit_cache import write_audit_cache
    from darnit_baseline.pending_data import question_audit, retain_question_audit

    audit_time = datetime(2026, 1, 1, tzinfo=UTC)
    now = audit_time

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr("darnit.core.audit_cache.datetime", Clock)
    operator = tmp_path / "operator.toml"
    config = "schema_version = 1\n"
    if ttl_seconds is not None:
        config += f"[cache]\nttl_seconds = {ttl_seconds}\n"
    if configured_store:
        config += f'\n[stores.cache]\nbackend = "local-fs"\nroot = "{tmp_path.as_posix()}/cache"\n'
    operator.write_text(config)
    operator.chmod(0o600)
    set_launch_options(operator)
    local_path = str(temp_git_repo)
    stores, key = _full_audit_cache_location(local_path, "openssf-baseline", None)
    try:
        write_audit_cache(
            local_path, [{"id": control, "status": "PASS"} for control in LICENSE_CONTROLS],
            {"PASS": len(LICENSE_CONTROLS)}, 3, "openssf-baseline", target=TARGET,
            operator_config_digest=resolve_operator_config(local_path).digest,
            store=stores.cache, cache_key=key,
        )
        cached = stores.cache.read(key)
    finally:
        stores.close_all()
    assert cached is not None
    now += timedelta(milliseconds=500)
    retain_question_audit(local_path, TARGET, cached, changed_keys=set())
    assert read_full_audit_cache(local_path, "openssf-baseline", level=3, target=TARGET) is None
    assert "license_type" not in pending_keys(temp_git_repo)

    now = audit_time + timedelta(seconds=age)
    retained = question_audit(local_path, TARGET)
    assert (retained is not None) is hit
    if retained is not None:
        assert retained["timestamp"] == cached["timestamp"]
    assert ("license_type" not in pending_keys(temp_git_repo)) is hit


def test_retained_question_audit_misses_after_operator_config_changes(temp_git_repo, tmp_path):
    from darnit.config.operator.loader import set_launch_options
    from darnit.tools.audit import run_sieve_audit
    from darnit_baseline.pending_data import question_audit, retain_question_audit

    repo = str(temp_git_repo)
    run_sieve_audit("integration", "project", repo, "main", framework_name="openssf-baseline", target=TARGET)
    cached = question_audit(repo, TARGET)
    assert cached is not None
    retain_question_audit(repo, TARGET, cached, changed_keys=set())
    assert read_full_audit_cache(repo, "openssf-baseline", level=3, target=TARGET) is None
    assert question_audit(repo, TARGET) is not None

    config = tmp_path / "operator.toml"
    config.write_text('schema_version = 1\n[controls."OSPS-DO-01.01"]\npasses = []\n', encoding="utf-8")
    config.chmod(0o600)
    set_launch_options(config)

    assert question_audit(repo, TARGET) is None


@pytest.mark.parametrize("invalidate", [None, "expired", "changed_checkout"])
def test_license_question_after_full_audit(tmp_path, invalidate):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "LICENSE").write_text(
        "MIT License\n\nPermission is hereby granted, free of charge, to any person obtaining a copy. The software is provided without warranty."
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "LICENSE"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Integration Test",
         "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
         "commit", "-qm", "Initial license"],
        check=True,
    )

    assert "license_type" in pending_keys(repo)
    responder = RecordedGhApi({
        "/repos/integration/project": {
            "body": {"owner": {"type": "Organization"}, "license": {"spdx_id": "MIT"}},
        },
    })
    previous = set_gh_api_responder(responder)
    try:
        audit_openssf_baseline(
            owner="integration", repo="project", local_path=str(repo), output_format="json",
        )
        cache = read_full_audit_cache(str(repo), "openssf-baseline", level=3, target=TARGET)
        assert cache is not None
        statuses = {result["id"]: result["status"] for result in cache["results"]}
        assert all(statuses[control] == "PASS" for control in LICENSE_CONTROLS), {control: statuses[control] for control in LICENSE_CONTROLS}
        assert "license_type" not in pending_keys(repo)

        if invalidate == "expired":
            stores, key = _full_audit_cache_location(str(repo), "openssf-baseline", None)
            try:
                cache["timestamp"] = "2000-01-01T00:00:00+00:00"
                stores.cache.write(key, cache)
            finally:
                stores.close_all()
        elif invalidate == "changed_checkout":
            (repo / "LICENSE").write_text("License decision still pending.\n")

        if invalidate:
            assert "license_type" in pending_keys(repo)
        if invalidate == "changed_checkout":
            audit_openssf_baseline(
                owner="integration", repo="project", local_path=str(repo), output_format="json",
            )
            assert "license_type" in pending_keys(repo)
    finally:
        set_gh_api_responder(previous)


@pytest.mark.parametrize("trusted", [True, False])
def test_confirmation_rounds_and_remediation_keep_license_skipped(tmp_path, trusted):
    from darnit.config.operator.loader import set_launch_options

    operator = tmp_path / "operator.toml"
    repos = [TARGET] if trusted else []
    operator.write_text(f"schema_version = 1\n[trust]\nrepos = {json.dumps(repos)}\n")
    operator.chmod(0o600)
    set_launch_options(operator, strict=False)
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / "LICENSE").write_text(
        "MIT License\nPermission is hereby granted to anyone. Provided without warranty."
    )
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Integration Test",
         "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
         "commit", "-qm", "Initial license"], check=True,
    )
    confirm_project_data(
        local_path=str(repo), owner="integration", repo="project",
        platform="github", ci_provider="other", has_releases=False,
    )
    if trusted:
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=Integration Test",
             "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
             "commit", "-qm", "Confirm platform context"], check=True,
        )
    previous = set_gh_api_responder(RecordedGhApi({
        "/repos/integration/project": {
            "body": {"owner": {"type": "Organization"}, "license": {"spdx_id": "MIT"}},
        },
    }))
    try:
        audit_openssf_baseline(owner="integration", repo="project", local_path=str(repo), output_format="json")
        initial_audit = read_full_audit_cache(str(repo), "openssf-baseline", level=3, target=TARGET)
        assert initial_audit is not None
        set_gh_api_responder(RecordedGhApi({}))
        answers = {
            "maintainers": ["@integration"], "governance_model": "other",
            "security_contact": "security@example.net", "has_subprojects": False,
            "is_library": False, "has_compiled_assets": False, "has_releases": False,
            "platform": "github", "ci_provider": "other", "required_status_checks": ["tests"],
        }
        rounds = 0
        while rounds < 10:
            response = get_pending_data(
                local_path=str(repo), owner="integration", repo="project", limit=4,
            )
            data = json.loads(response.split("\n---\n", 1)[-1])
            assert data["status"] != "error", data
            assert "license_type" not in {q["key"] for q in data["questions"]}
            assert "license_type" in {q["key"] for q in data["skipped_questions"]}
            if data["status"] == "complete":
                break
            batch = {q["key"]: answers[q["key"]] for q in data["questions"]}
            confirm_project_data(local_path=str(repo), owner="integration", repo="project", **batch)
            rounds += 1
        else:
            pytest.fail("Question collection did not finish")

        assert rounds >= 2
        assert (repo / ".project/darnit.yaml").exists() == trusted

        stores, key = _full_audit_cache_location(str(repo), "openssf-baseline", None)
        try:
            retained = stores.cache.read(key + ":pending-data")
            assert retained is not None
            assert retained["timestamp"] == initial_audit["timestamp"]
            stores.cache.write(key + ":pending-data", {
                **retained, "timestamp": "2000-01-01T00:00:00+00:00",
            })
            assert "license_type" in pending_keys(repo)
            stores.cache.write(key + ":pending-data", retained)
        finally:
            stores.close_all()

        preview = remediate_audit_findings(
            local_path=str(repo), owner="integration", repo="project", dry_run=True,
        )
        assert "Cannot remediate yet" not in preview
        assert "Error:" not in preview, preview
        assert "Pending context keys: license_type" not in preview

        # An unrelated file edit must invalidate retained evidence even when
        # confirmations have already made the repository dirty.
        (repo / "LICENSE").write_text("License decision still pending.")
        assert "license_type" in pending_keys(repo)
    finally:
        set_gh_api_responder(previous)
