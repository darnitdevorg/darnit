"""Outcomes say what remediation actually did (feature 043, US4, SC-004, quickstart V5).

A mixed fixture runs through the real orchestrator, executor and re-check
(framework-design.md 15.4, 15.5):

| Control  | Fixture case                     | Expected outcome                 |
|----------|----------------------------------|----------------------------------|
| T-SEC    | SECURITY.md exists               | ``unchanged`` / already_exists   |
| T-CONTRIB| CONTRIBUTING.md created          | ``fixed``                        |
| T-STILL  | changed but still failing        | ``changed_not_passing``          |
| T-LOOKUP | re-check lookup fails            | ``changed_not_verified``         |
| T-ERR    | handler error (raises)           | ``error``                        |
| T-INC    | handler returns INCONCLUSIVE     | never ``fixed``                  |
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from darnit.config.framework_schema import (
    ControlConfig,
    FrameworkConfig,
    FrameworkMetadata,
    HandlerInvocation,
    RemediationConfig,
    TemplateConfig,
)
from darnit.config.merger import merge_configs
from darnit.core import audit_cache
from darnit.remediation.plan import FileChange
from darnit.sieve.handler_registry import HandlerResult, HandlerResultStatus, get_sieve_handler_registry
from darnit.tools import audit
from darnit_baseline.remediation import orchestrator

OWNER, REPO = "example-org", "example"
INCONCLUSIVE_HANDLER = "test_inconclusive_remediation"
# A registered step type that fails when run: an unregistered one fails
# loading (feature 044, FR-009), so it no longer reaches the executor.
CRASHING_HANDLER = "test_crashing_remediation"


def _present(path: str) -> list[HandlerInvocation]:
    return [HandlerInvocation(handler="file_exists", files=[path], existence=True)]


def _create(path: str) -> RemediationConfig:
    return RemediationConfig(handlers=[HandlerInvocation(handler="file_create", path=path, content=f"# {path}\n")])


def _control(passes: list[HandlerInvocation], remediation: RemediationConfig) -> ControlConfig:
    return ControlConfig(name="Test", description="Test control", level=1, passes=passes, remediation=remediation)


FRAMEWORK = FrameworkConfig(
    metadata=FrameworkMetadata(name="openssf-baseline", display_name="Test", version="1.0"),
    controls={
        "T-SEC": _control(_present("SECURITY.md"), _create("SECURITY.md")),
        "T-CONTRIB": _control(_present("CONTRIBUTING.md"), _create("CONTRIBUTING.md")),
        "T-STILL": _control(_present("REQUIRED.md"), _create("NOTES.md")),
        "T-LOOKUP": _control(
            [HandlerInvocation(handler="exec", command=["darnit-test-no-such-binary"])], _create("LOOKUP.md")
        ),
        "T-ERR": _control(
            _present("ERR.md"), RemediationConfig(handlers=[HandlerInvocation(handler=CRASHING_HANDLER)])
        ),
        "T-INC": _control(
            _present("INC.md"), RemediationConfig(handlers=[HandlerInvocation(handler=INCONCLUSIVE_HANDLER)])
        ),
    },
)
EXPECTED = {
    "T-SEC": "unchanged",
    "T-CONTRIB": "fixed",
    "T-STILL": "changed_not_passing",
    "T-LOOKUP": "changed_not_verified",
    "T-ERR": "error",
    "T-INC": "unchanged",
}


def _inconclusive(config: dict, context) -> HandlerResult:
    change = FileChange(path="INC.md", action="create", content="# INC\n")
    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message="could not decide",
        evidence={"file_changes": [change.model_dump(mode="json")]},
    )


def _crashing(config: dict, context) -> HandlerResult:
    raise RuntimeError("remediation handler failed")


@pytest.fixture(autouse=True)
def inconclusive_handler():
    registry = get_sieve_handler_registry()
    registry.register(
        INCONCLUSIVE_HANDLER, phase="deterministic", handler_fn=_inconclusive, supports_plan=True, settings=()
    )
    registry.register(CRASHING_HANDLER, phase="deterministic", handler_fn=_crashing, supports_plan=True, settings=())
    yield
    registry._handlers.pop(INCONCLUSIVE_HANDLER, None)
    registry._handlers.pop(CRASHING_HANDLER, None)


@pytest.fixture(autouse=True)
def synthetic_framework(monkeypatch: pytest.MonkeyPatch) -> None:
    results = [{"id": cid, "status": "FAIL"} for cid in FRAMEWORK.controls]
    monkeypatch.setattr(orchestrator, "_get_framework_config", lambda: FRAMEWORK)
    monkeypatch.setattr(audit_cache, "read_audit_cache", lambda *_a, **_k: {"results": results})


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=path, check=True)
    (path / "SECURITY.md").write_text("# Existing policy\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return path


def _run_block(output: str) -> dict:
    blocks = re.findall(r"```json\n(.*?)\n```", output, re.DOTALL)
    assert blocks, output
    return json.loads(blocks[-1])


def _apply(repo: Path) -> tuple[str, dict]:
    output = orchestrator.remediate_audit_findings(local_path=str(repo), owner=OWNER, repo=REPO, dry_run=False)
    return output, _run_block(output)


def _specs() -> list:
    from darnit.config.control_loader import load_controls_from_effective

    return load_controls_from_effective(merge_configs(FRAMEWORK))


def _fresh_audit(repo: Path) -> dict[str, str]:
    results, _ = audit.run_sieve_audit(
        OWNER, REPO, str(repo), "main", controls=_specs(), framework_name="openssf-baseline", write_cache=False
    )
    return {r["id"]: r["status"] for r in results}


@pytest.mark.integration
def test_each_case_gets_its_own_outcome(repo: Path) -> None:
    _, run = _apply(repo)

    outcomes = {o["control_id"]: o for o in run["outcomes"]}
    assert {cid: o["kind"] for cid, o in outcomes.items()} == EXPECTED
    assert "already_exists" in outcomes["T-SEC"]["reason"]
    assert outcomes["T-SEC"]["recheck"] is None, "a control whose remediation changed nothing is not re-checked"
    assert outcomes["T-CONTRIB"]["recheck"]["status"] == "PASS"
    assert [c["path"] for c in outcomes["T-CONTRIB"]["file_changes"]] == ["CONTRIBUTING.md"]
    assert outcomes["T-STILL"]["recheck"]["status"] != "PASS"
    assert outcomes["T-LOOKUP"]["recheck"]["status"] == "ERROR"
    assert outcomes["T-LOOKUP"]["error"]["class"] == "missing_tool"
    assert outcomes["T-ERR"]["error"]["cause"]
    assert "inconclusive" in outcomes["T-INC"]["reason"]
    assert not (repo / "INC.md").exists(), "an INCONCLUSIVE step's changes are not written"


@pytest.mark.integration
def test_summary_counts_equal_outcome_counts(repo: Path) -> None:
    output, run = _apply(repo)

    counts = Counter(o["kind"] for o in run["outcomes"])
    assert {k: v for k, v in run["summary"].items() if v} == dict(counts)
    report = output.split("```json")[0]
    for kind, count in counts.items():
        assert f"| {kind} | {count} |" in report


@pytest.mark.integration
def test_every_fixed_control_passes_a_fresh_audit(repo: Path) -> None:
    _, run = _apply(repo)

    fresh = _fresh_audit(repo)
    fixed = [o["control_id"] for o in run["outcomes"] if o["kind"] == "fixed"]
    assert fixed == ["T-CONTRIB"]
    assert all(fresh[cid] == "PASS" for cid in fixed)
    unchanged_targets = [o["control_id"] for o in run["outcomes"] if not o["file_changes"] and not o["change_sets"]]
    assert not set(unchanged_targets) & set(fixed)


@pytest.mark.integration
def test_recheck_leaves_the_full_audit_cache_byte_identical(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audit_cache.write_audit_cache(str(repo), [{"id": "T-SEC", "status": "FAIL"}], {"FAIL": 1}, 3, "openssf-baseline")
    cache_file = audit_cache._get_cache_dir(str(repo)) / audit_cache.CACHE_FILENAME
    before = cache_file.read_bytes()
    invalidated: list[str] = []
    monkeypatch.setattr(audit_cache, "invalidate_audit_cache", lambda path, **_k: invalidated.append(path))

    _, run = _apply(repo)

    assert any(o["recheck"] for o in run["outcomes"]), "the re-check ran"
    assert cache_file.read_bytes() == before
    assert invalidated == [str(repo)], "a run that changed files invalidates the cache once, after the re-check"


@pytest.mark.integration
def test_recheck_that_cannot_run_is_not_verified(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a, **_k):
        raise RuntimeError("sieve unavailable")

    monkeypatch.setattr(audit, "run_sieve_audit", broken)

    _, run = _apply(repo)

    changed = [o for o in run["outcomes"] if any(c["action"] != "none" for c in o["file_changes"])]
    assert {o["control_id"] for o in changed} == {"T-CONTRIB", "T-STILL", "T-LOOKUP"}
    for outcome in changed:
        assert outcome["kind"] == "changed_not_verified"
        assert "sieve unavailable" in outcome["error"]["cause"]


@pytest.mark.integration
def test_preview_has_no_outcomes_and_writes_nothing(repo: Path) -> None:
    output = orchestrator.remediate_audit_findings(local_path=str(repo), owner=OWNER, repo=REPO)

    run = _run_block(output)
    assert run["mode"] == "preview" and run["outcomes"] == []
    assert not (repo / "CONTRIBUTING.md").exists()


@pytest.mark.integration
def test_preview_reports_a_template_error_and_does_not_list_it_as_would_apply(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = FrameworkConfig(
        metadata=FrameworkMetadata(name="openssf-baseline", display_name="Test", version="1.0"),
        templates={"broken": TemplateConfig(content="Repository: << REOP >>\n")},
        controls={
            "T-BROKEN": _control(
                _present("SUPPORT.md"),
                RemediationConfig(
                    handlers=[HandlerInvocation(handler="file_create", path="SUPPORT.md", template="broken")]
                ),
            ),
        },
    )
    monkeypatch.setattr(orchestrator, "_get_framework_config", lambda: broken)
    monkeypatch.setattr(
        audit_cache, "read_audit_cache", lambda *_a, **_k: {"results": [{"id": "T-BROKEN", "status": "FAIL"}]}
    )

    output = orchestrator.remediate_audit_findings(local_path=str(repo), owner=OWNER, repo=REPO)

    report = output.split("```json")[0]
    assert "## Would Apply (0 remediations)" in report
    errors = report.split("## Errors (1)")[1]
    assert "### T-BROKEN" in errors
    assert "template 'broken': uses an undefined variable" in errors
    assert not (repo / "SUPPORT.md").exists()


@pytest.mark.integration
def test_run_sieve_audit_without_cache_write(repo: Path) -> None:
    cache_file = audit_cache._get_cache_dir(str(repo)) / audit_cache.CACHE_FILENAME
    cache_file.unlink(missing_ok=True)

    audit.run_sieve_audit(
        OWNER, REPO, str(repo), "main", controls=_specs(), framework_name="openssf-baseline", write_cache=False
    )
    assert not cache_file.exists()

    # cache_filtered=False: a caller that passes its own controls says whether
    # they are the full set. Unstated, the audit is cached as filtered (#542).
    audit.run_sieve_audit(
        OWNER, REPO, str(repo), "main", controls=_specs(), framework_name="openssf-baseline", cache_filtered=False
    )
    assert cache_file.exists()


UNSAFE_FRAMEWORK = FrameworkConfig(
    metadata=FrameworkMetadata(name="openssf-baseline", display_name="Test", version="1.0"),
    controls={
        "T-UNSAFE": _control(
            _present("UNSAFE.md"),
            RemediationConfig(
                safe=False,
                handlers=[HandlerInvocation(handler="file_create", path="UNSAFE.md", content="# UNSAFE.md\n")],
            ),
        ),
    },
)


@pytest.fixture
def unsafe_framework(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orchestrator, "_get_framework_config", lambda: UNSAFE_FRAMEWORK)
    monkeypatch.setattr(
        audit_cache, "read_audit_cache", lambda *_a, **_k: {"results": [{"id": "T-UNSAFE", "status": "FAIL"}]}
    )


def _unsafe_digest(repo: Path) -> str:
    preview = _run_block(orchestrator.remediate_audit_findings(local_path=str(repo), owner=OWNER, repo=REPO))
    [item] = [item for item in preview["plan"] if item["requires_individual_approval"]]
    return item["digest"]


@pytest.mark.integration
def test_unapproved_individual_item_needs_approval(repo: Path, unsafe_framework: None) -> None:
    """T055b: a gated plan item is ``needs_approval``, not ``error`` (framework-design 15.3, 15.4)."""
    digest = _unsafe_digest(repo)

    output, run = _apply(repo)

    [outcome] = run["outcomes"]
    assert outcome["kind"] == "needs_approval"
    assert outcome["file_changes"] == [], "nothing was written, so no file change is reported"
    assert digest in outcome["reason"]
    assert outcome["error"] is None
    assert run["approvals"] == []
    assert not (repo / "UNSAFE.md").exists()
    assert digest in output.split("```json")[0]


@pytest.mark.integration
def test_individually_approved_item_is_applied_and_recorded(repo: Path, unsafe_framework: None) -> None:
    """T055b: the item's own digest approves it; the approval is recorded in ``RemediationRun.approvals``."""
    digest = _unsafe_digest(repo)

    output = orchestrator.remediate_audit_findings(
        local_path=str(repo), owner=OWNER, repo=REPO, dry_run=False, approve=[digest]
    )
    run = _run_block(output)

    [outcome] = run["outcomes"]
    assert outcome["kind"] == "fixed"
    assert (repo / "UNSAFE.md").read_text(encoding="utf-8") == "# UNSAFE.md\n"
    assert [a["digest"] for a in run["approvals"]] == [digest]


KEPT_FRAMEWORK = FrameworkConfig(
    metadata=FrameworkMetadata(name="openssf-baseline", display_name="Test", version="1.0"),
    controls={
        "T-KEPT": _control(
            _present("NEW.md"),
            RemediationConfig(
                handlers=[
                    HandlerInvocation(handler="file_create", path="NEW.md", content="# NEW.md\n"),
                    HandlerInvocation(handler="file_create", path="SECURITY.md", content="# Policy\n", overwrite=True),
                ]
            ),
        ),
    },
)


@pytest.mark.integration
def test_changed_outcome_lists_files_kept_for_user_changes(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """framework-design 15.4: a partial apply reports the file it kept, not only the file it wrote."""
    monkeypatch.setattr(orchestrator, "_get_framework_config", lambda: KEPT_FRAMEWORK)
    monkeypatch.setattr(
        audit_cache, "read_audit_cache", lambda *_a, **_k: {"results": [{"id": "T-KEPT", "status": "FAIL"}]}
    )
    (repo / "SECURITY.md").write_text("# Policy being edited\n", encoding="utf-8")

    _, run = _apply(repo)

    [outcome] = run["outcomes"]
    assert outcome["kind"] == "fixed"
    changes = {c["path"]: (c["action"], c["reason"]) for c in outcome["file_changes"]}
    assert changes == {"NEW.md": ("create", None), "SECURITY.md": ("none", "user_changes_present")}
    assert (repo / "SECURITY.md").read_text(encoding="utf-8") == "# Policy being edited\n"


@pytest.mark.integration
def test_invalid_platform_context_shows_error_in_preview_and_apply(
    repo: Path, trusted_target: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 2 (#697): an empty/invalid context value fails preview under Errors, never Would Apply."""
    from darnit.config import context_resolve
    from darnit.config.context_schema import ContextDefinition, ContextType

    owner, repo_name = trusted_target
    platform_framework = FrameworkConfig(
        metadata=FrameworkMetadata(name="openssf-baseline", display_name="Test", version="1.0"),
        context={
            "required_status_checks": ContextDefinition(type=ContextType.LIST, prompt="Status checks?"),
        },
        controls={
            "T-QA": _control(
                _present("NONEXISTENT.md"),
                RemediationConfig(
                    handlers=[
                        HandlerInvocation(
                            handler="platform_setting",
                            target="branch_protection",
                            require={"require_status_checks": ["${context.required_status_checks}"]},
                        )
                    ]
                ),
            ),
        },
    )
    monkeypatch.setattr(orchestrator, "_get_framework_config", lambda: platform_framework)
    monkeypatch.setattr(
        audit_cache, "read_audit_cache", lambda *_a, **_k: {"results": [{"id": "T-QA", "status": "FAIL"}]}
    )

    # Simulate an empty list slipping past confirmation into usable context.
    orig_resolve = context_resolve.resolve_context

    def fake_resolve(*args, **kwargs):
        res = orig_resolve(*args, **kwargs)
        monkeypatch.setattr(res, "usable", lambda: {"required_status_checks": []})
        monkeypatch.setattr(res, "unusable_keys", lambda: set())
        return res

    monkeypatch.setattr(context_resolve, "resolve_context", fake_resolve)

    preview_output = orchestrator.remediate_audit_findings(
        local_path=str(repo), owner=owner, repo=repo_name, dry_run=True
    )
    preview_run = _run_block(preview_output)
    preview_md = preview_output.split("```json")[0]
    assert preview_run["plan"] == []
    assert "## Errors (1)" in preview_md
    assert "## Would Apply (0 remediations)" in preview_md
    assert "empty list" in preview_md

    apply_output = orchestrator.remediate_audit_findings(
        local_path=str(repo), owner=owner, repo=repo_name, dry_run=False
    )
    apply_run = _run_block(apply_output)
    assert apply_run["summary"]["error"] == 1
    assert apply_run["outcomes"][0]["kind"] == "error"
    assert "empty list" in apply_run["outcomes"][0]["error"]["cause"]


@pytest.mark.integration
def test_changed_plan_since_preview_reports_unchanged_stale_preview(repo: Path) -> None:
    preview_output = orchestrator.remediate_audit_findings(local_path=str(repo), owner=OWNER, repo=REPO, dry_run=True)
    preview_run = _run_block(preview_output)

    # Approve everything EXCEPT T-CONTRIB has a stale/different digest approved
    stale_approvals = [
        item["digest"]
        if item["control_id"] != "T-CONTRIB"
        else "sha256:0000000000000000000000000000000000000000000000000000000000000000"
        for item in preview_run["plan"]
    ]

    output = orchestrator.remediate_audit_findings(
        local_path=str(repo),
        owner=OWNER,
        repo=REPO,
        dry_run=False,
        approve=stale_approvals,
    )
    run = _run_block(output)
    contrib = next(o for o in run["outcomes"] if o["control_id"] == "T-CONTRIB")
    assert contrib["kind"] == "unchanged"
    assert contrib["reason"] == "stale_preview"
    assert not (repo / "CONTRIBUTING.md").exists()


def _threat_model_and_policy_framework() -> FrameworkConfig:
    return FrameworkConfig(
        metadata=FrameworkMetadata(name="openssf-baseline", display_name="Test", version="1.0"),
        controls={
            "OSPS-SA-03.02": _control(
                _present("docs/threatmodel/SUMMARY.md"),
                RemediationConfig(
                    handlers=[
                        HandlerInvocation(
                            handler="generate_threat_model",
                            path="docs/threatmodel/SUMMARY.md",
                            project_reference="security.threat_model",
                            overwrite=False,
                        )
                    ]
                ),
            ),
            "OSPS-VM-02.01": _control(
                _present("SECURITY.md"),
                RemediationConfig(
                    handlers=[
                        HandlerInvocation(
                            handler="file_create",
                            path="SECURITY.md",
                            content="# Security Policy\n",
                            project_reference="security.policy",
                        )
                    ]
                ),
            ),
        },
    )


def _init_git_repo_with_excluded_dir(tmp_path: Path) -> Path:
    from darnit_baseline.implementation import OSPSBaselineImplementation

    OSPSBaselineImplementation().register_handlers()

    path = tmp_path / "sample-repo"
    path.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "T"],
        ["remote", "add", "origin", "https://github.com/example-org/sample-repo.git"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True)
    (path / ".gitignore").write_text("build/\n", encoding="utf-8")
    (path / "build").mkdir()
    (path / "build" / "ignored.py").write_text("import subprocess\n", encoding="utf-8")
    (path / "app.py").write_text("import subprocess\n\ndef run(cmd):\n    return subprocess.run(cmd)\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", "app.py"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return path


@pytest.mark.integration
def test_preview_and_apply_with_excluded_dir_threat_model_and_project_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preview and apply agree on a git repo with excluded dirs, a threat model, and a project_reference."""
    fw = _threat_model_and_policy_framework()
    monkeypatch.setattr(orchestrator, "_get_framework_config", lambda: fw)
    monkeypatch.setattr(
        audit_cache,
        "read_audit_cache",
        lambda *_a, **_k: {"results": [{"id": cid, "status": "FAIL"} for cid in fw.controls]},
    )

    git_repo = _init_git_repo_with_excluded_dir(tmp_path)
    preview_output = orchestrator.remediate_audit_findings(local_path=str(git_repo), owner="", repo="", dry_run=True)
    preview_run = _run_block(preview_output)
    approvals = [item["digest"] for item in preview_run["plan"]]
    assert len(approvals) >= 2

    apply_output = orchestrator.remediate_audit_findings(
        local_path=str(git_repo),
        owner="",
        repo="",
        dry_run=False,
        approve=approvals,
    )
    apply_run = _run_block(apply_output)
    assert all("stale_preview" not in (o.get("reason") or "") for o in apply_run["outcomes"]), apply_run
    assert {o["control_id"]: o["kind"] for o in apply_run["outcomes"]} == {
        "OSPS-SA-03.02": "fixed",
        "OSPS-VM-02.01": "fixed",
    }
    summary_text = (git_repo / "docs" / "threatmodel" / "SUMMARY.md").read_text(encoding="utf-8")
    assert "darnit-preview" not in summary_text
    assert "`example-org/sample-repo`" in summary_text


@pytest.mark.integration
def test_cascade_refusal_names_earlier_refused_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When an earlier control is refused, a downstream control intersecting .project/project.yaml names it."""
    fw = _threat_model_and_policy_framework()
    monkeypatch.setattr(orchestrator, "_get_framework_config", lambda: fw)
    monkeypatch.setattr(
        audit_cache,
        "read_audit_cache",
        lambda *_a, **_k: {"results": [{"id": cid, "status": "FAIL"} for cid in fw.controls]},
    )

    git_repo = _init_git_repo_with_excluded_dir(tmp_path)
    preview_output = orchestrator.remediate_audit_findings(local_path=str(git_repo), owner="", repo="", dry_run=True)
    preview_run = _run_block(preview_output)

    # Approve VM-02.01 cleanly, but pass a stale digest for SA-03.02 so SA-03.02 refuses first.
    approvals = [
        item["digest"]
        if item["control_id"] != "OSPS-SA-03.02"
        else "sha256:0000000000000000000000000000000000000000000000000000000000000000"
        for item in preview_run["plan"]
    ]

    apply_output = orchestrator.remediate_audit_findings(
        local_path=str(git_repo),
        owner="",
        repo="",
        dry_run=False,
        approve=approvals,
    )
    apply_run = _run_block(apply_output)
    outcomes = {o["control_id"]: o for o in apply_run["outcomes"]}
    assert outcomes["OSPS-SA-03.02"]["kind"] == "unchanged"
    assert outcomes["OSPS-SA-03.02"]["reason"] == "stale_preview"
    assert outcomes["OSPS-VM-02.01"]["kind"] == "unchanged"
    assert "OSPS-SA-03.02" in (outcomes["OSPS-VM-02.01"].get("reason") or "")
    assert "OSPS-SA-03.02" in apply_output
