import json
import re
import subprocess
from unittest.mock import patch

import pytest

from darnit.config.framework_schema import (
    ControlConfig,
    FrameworkConfig,
    FrameworkMetadata,
    HandlerInvocation,
    RemediationConfig,
    TemplateConfig,
)
from darnit.remediation import manifest
from darnit.remediation.executor import RemediationResult
from darnit.remediation.plan import FileChange, PlanItem, content_digest
from darnit_baseline.remediation.orchestrator import (
    _apply_declarative_remediation,
    remediate_audit_findings,
)


@pytest.fixture
def mock_framework() -> FrameworkConfig:
    """Provide a minimal FrameworkConfig for testing orchestrator."""
    framework = FrameworkConfig(
        metadata=FrameworkMetadata(name="Test", display_name="Test", version="1.0"),
        controls={
            "OSPS-GV-01.01": ControlConfig(
                name="Governance",
                description="Test Governance Control",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    type="declarative",
                    strategy="first_match",
                    handlers=[HandlerInvocation(handler="file_create", path="GOVERNANCE.md", template="test_template")],
                    project_update={"governance": "updated"},
                ),
            ),
            "OSPS-AC-01.01": ControlConfig(
                name="Access Control",
                description="Test Access Control - Error Path",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    type="declarative",
                    strategy="all",
                    handlers=[
                        HandlerInvocation(handler="error_handler"),
                        HandlerInvocation(handler="file_create", path="NEVER.md"),
                    ],
                ),
            ),
        },
        templates={"test_template": TemplateConfig(content="Test content with vars: {{ project.governance }}")},
    )
    return framework


# ---------------------------------------------------------
# Phase 1: Happy Path & Template Resolution / Executor
# ---------------------------------------------------------


@patch("darnit_baseline.remediation.orchestrator._get_framework_config")
@patch("darnit_baseline.remediation.orchestrator.RemediationExecutor")
@patch("darnit.core.audit_cache.read_audit_cache")
@patch("darnit_baseline.remediation.orchestrator._preflight_context_check")
def test_remediate_audit_findings_happy_path(
    mock_preflight,
    mock_read_cache,
    mock_executor_class,
    mock_get_framework,
    mock_framework,
    temp_git_repo,
):
    """Test successful remediation of a single failing control."""
    # Setup mocks
    mock_get_framework.return_value = mock_framework

    mock_read_cache.return_value = {
        "results": [
            {"id": "OSPS-GV-01.01", "status": "FAIL"},
            {"id": "OSPS-AC-01.01", "status": "PASS"},  # Should be ignored
        ]
    }

    # Pre-flight check passes
    mock_preflight.return_value = (True, [])

    # Mock executor.execute
    mock_executor = mock_executor_class.return_value
    mock_executor.execute.return_value = RemediationResult(
        success=True,
        control_id="OSPS-GV-01.01",
        remediation_type="declarative",
        message="Created GOVERNANCE.md",
        dry_run=False,
        details={"handlers": [{"handler": "file_create", "status": "pass"}]},
    )

    # Execute
    result_markdown = remediate_audit_findings(
        local_path=str(temp_git_repo), owner="test-owner", repo="test-repo", dry_run=False, enhance_with_llm=False
    )

    # Feature 043 (FR-017, FR-019): a successful handler that wrote nothing
    # is reported "unchanged" from the structured result, never as a fix.
    assert "OSPS-GV-01.01" in result_markdown
    run = json.loads(re.findall(r"```json\n(.*?)\n```", result_markdown, re.DOTALL)[-1])
    assert [(o["control_id"], o["kind"]) for o in run["outcomes"]] == [("OSPS-GV-01.01", "unchanged")]
    mock_executor.execute.assert_called_once()

    call_args = mock_executor.execute.call_args[1]
    assert call_args["control_id"] == "OSPS-GV-01.01"
    assert call_args["dry_run"] is False


@patch("darnit_baseline.remediation.orchestrator.RemediationExecutor")
def test_apply_declarative_remediation_leaves_project_update_to_the_executor(
    mock_executor_class,
    mock_framework,
    temp_git_repo,
):
    """The executor is the single writer of project_update (feature 043, research R6).

    It writes project_update through the run manifest after a successful
    apply; the orchestrator writing it again would be a second, unrecorded
    write path.
    """
    mock_executor = mock_executor_class.return_value
    mock_executor.execute.return_value = RemediationResult(
        success=True,
        control_id="OSPS-GV-01.01",
        remediation_type="declarative",
        message="Success",
        dry_run=False,
        details={},
    )

    control = mock_framework.controls["OSPS-GV-01.01"]

    result = _apply_declarative_remediation(
        control_id="OSPS-GV-01.01",
        remediation_config=control.remediation,
        templates=mock_framework.templates,
        local_path=str(temp_git_repo),
        owner="owner",
        repo="repo",
        dry_run=False,
    )

    assert result["status"] == "applied"
    assert not (temp_git_repo / ".project").exists()


# ---------------------------------------------------------
# Phase 3: Error Recovery
# ---------------------------------------------------------


@patch("darnit_baseline.remediation.orchestrator.RemediationExecutor")
def test_apply_declarative_remediation_error_recovery(
    mock_executor_class,
    mock_framework,
    temp_git_repo,
):
    """Test that handler exceptions are cleanly caught and turned into error statuses."""
    mock_executor = mock_executor_class.return_value
    mock_executor.execute.side_effect = ValueError("Jinja template rendering failed")

    control = mock_framework.controls["OSPS-GV-01.01"]

    # This should not raise an exception
    result = _apply_declarative_remediation(
        control_id="OSPS-GV-01.01",
        remediation_config=control.remediation,
        templates=mock_framework.templates,
        local_path=str(temp_git_repo),
        owner="owner",
        repo="repo",
        dry_run=False,
    )

    assert result["status"] == "error"
    assert "Jinja template rendering failed" in result["message"]


# ---------------------------------------------------------
# Phase 5: Dry Run Mode
# ---------------------------------------------------------


@patch("darnit_baseline.remediation.orchestrator._get_framework_config")
@patch("darnit.core.audit_cache.read_audit_cache")
@patch("darnit_baseline.remediation.orchestrator._preflight_context_check")
@patch("darnit_baseline.remediation.orchestrator.RemediationExecutor")
def test_remediate_audit_findings_dry_run(
    mock_executor_class,
    mock_preflight,
    mock_read_cache,
    mock_get_framework,
    mock_framework,
    temp_git_repo,
):
    """Test that dry_run=True sets the would_apply status and prevents changes."""
    mock_get_framework.return_value = mock_framework
    mock_read_cache.return_value = {"results": [{"id": "OSPS-GV-01.01", "status": "FAIL"}]}
    mock_preflight.return_value = (True, [])

    planned = FileChange(path="GOVERNANCE.md", action="create", content="# Governance\n")
    item = PlanItem(control_id="OSPS-GV-01.01", step="file_create[0]", file_changes=[planned], previewable=True)
    mock_executor = mock_executor_class.return_value
    mock_executor.execute.return_value = RemediationResult(
        success=True,
        control_id="OSPS-GV-01.01",
        remediation_type="declarative",
        message="Would execute 1 remediation handler(s)",
        dry_run=True,
        details={},
        plan=[item],
        file_changes=[planned],
    )

    result_markdown = remediate_audit_findings(
        local_path=str(temp_git_repo),
        owner="owner",
        repo="repo",
        dry_run=True,
    )

    # Feature 043 FR-021: the preview lists the planned changes and their
    # digests (was: only the remediation type of each control).
    assert "Would Apply" in result_markdown
    assert "OSPS-GV-01.01" in result_markdown
    assert "`GOVERNANCE.md`: would be created" in result_markdown
    run = json.loads(re.findall(r"```json\n(.*?)\n```", result_markdown, re.DOTALL)[-1])
    assert [p["digest"] for p in run["plan"]] == [item.digest]

    # Verify no file was created by checking test repo
    assert not (temp_git_repo / "GOVERNANCE.md").exists()


@patch("darnit_baseline.remediation.orchestrator._get_framework_config")
@patch("darnit.core.audit_cache.read_audit_cache")
@patch("darnit_baseline.remediation.orchestrator._preflight_context_check")
def test_remediate_audit_findings_unconfirmed_context_partitions_controls(
    mock_preflight,
    mock_read_cache,
    mock_get_framework,
    mock_framework,
    temp_git_repo,
):
    """When some controls require unconfirmed context and others are ready,

    the ready controls proceed to Would Apply while unconfirmed ones report
    needs_confirmation (#767).
    """
    mock_get_framework.return_value = mock_framework
    mock_read_cache.return_value = {
        "results": [
            {"id": "OSPS-GV-01.01", "status": "FAIL"},
            {"id": "OSPS-AC-01.01", "status": "FAIL"},
        ]
    }
    # GV-01.01 is blocked by missing context, AC-01.01 is ready
    mock_preflight.return_value = (
        False,
        {
            "missing_context": ["maintainers"],
            "key_to_controls": {"maintainers": ["OSPS-GV-01.01"]},
            "prompts": ["Please confirm maintainers."],
            "auto_detected": {},
            "candidates": {},
        },
    )

    with patch(
        "darnit_baseline.remediation.orchestrator._apply_control_remediation"
    ) as mock_apply:
        mock_apply.side_effect = lambda control_id, **kwargs: (
            {
                "control_id": control_id,
                "status": "needs_confirmation",
                "description": "Test Governance Control",
                "controls": [control_id],
                "missing_context": ["maintainers"],
                "result": "Please confirm maintainers.",
            }
            if control_id == "OSPS-GV-01.01"
            else {
                "control_id": control_id,
                "status": "would_apply",
                "description": "Test Access Control",
                "controls": [control_id],
                "plan": [],
            }
        )
        result = remediate_audit_findings(
            local_path=str(temp_git_repo),
            owner="test-owner",
            repo="test-repo",
            dry_run=True,
        )

    assert "Would Apply" in result
    assert "Needs Confirmation" in result
    assert "OSPS-GV-01.01" in result
    assert "OSPS-AC-01.01" in result
    assert "BLOCKED: Remediation Cannot Proceed" not in result


def test_preflight_context_check_aggregates_all_controls_per_key(temp_git_repo):
    """Verify key_to_controls maps a context key to ALL controls requiring it (#767)."""
    from darnit_baseline.remediation.orchestrator import _preflight_context_check

    ready, info = _preflight_context_check(
        control_ids=["OSPS-GV-01.01", "OSPS-GV-01.02", "OSPS-GV-04.01"],
        local_path=str(temp_git_repo),
        owner="test-owner",
        repo="test-repo",
    )
    assert not ready
    assert "maintainers" in info["missing_context"]
    assert set(info["key_to_controls"]["maintainers"]) == {
        "OSPS-GV-01.01",
        "OSPS-GV-01.02",
        "OSPS-GV-04.01",
    }


# ---------------------------------------------------------
# Phase 4: Side Effects (LLM Enhancement)
# ---------------------------------------------------------


@pytest.fixture
def stub_enhancer():
    with (
        patch("darnit_baseline.remediation.enhancer.is_enhanceable", return_value=True),
        patch("darnit_baseline.remediation.enhancer.get_enhancement_type", return_value="architecture"),
        patch("darnit_baseline.remediation.enhancer.enhance_generated_file", return_value="# Enriched\n") as enhance,
    ):
        yield enhance


def _enhanced(repo, path: str, *, dry_run: bool, run_id: str | None = None, approve=()) -> dict:
    from darnit.remediation.platform import PlatformSession
    from darnit.remediation.platform.policy import ResolvedPolicy

    for key, value in (("commit.gpgsign", "false"), ("core.hooksPath", ".git/hooks")):
        subprocess.run(["git", "config", "--local", key, value], cwd=repo, check=True, capture_output=True)
    config = RemediationConfig(handlers=[HandlerInvocation(handler="file_create", path=path, content="# Generated\n")])
    return _apply_declarative_remediation(
        control_id="OSPS-GV-01.01",
        remediation_config=config,
        templates={},
        local_path=str(repo),
        owner="owner",
        repo="repo",
        dry_run=dry_run,
        enhance_with_llm=True,
        platform=PlatformSession("github.com/owner/repo", policy=ResolvedPolicy(), approvals=approve),
        run_id=run_id,
    )


def _enhanced_apply(repo, path: str, run_id: str, approve=()) -> dict:
    return _enhanced(repo, path, dry_run=False, run_id=run_id, approve=approve)


def _enhancement_item(preview: dict) -> dict:
    [item] = [i for i in preview["plan"] if i["step"].startswith("llm_enhance[")]
    return item


def test_llm_enhancement_never_touches_a_file_that_already_existed(stub_enhancer, temp_git_repo):
    """framework-design 4.3, scenario "Customizing a file that already existed"."""
    readme = temp_git_repo / "README.md"
    before = readme.read_bytes()

    result = _enhanced_apply(temp_git_repo, "README.md", manifest.new_run_id())

    assert readme.read_bytes() == before
    assert result["enhanced"] is False
    stub_enhancer.assert_not_called()


def test_preview_lists_the_enhancement_as_an_item_that_cannot_be_previewed(stub_enhancer, temp_git_repo):
    """FR-023: the LLM's output cannot be computed in advance, so it is its own item needing approval."""
    preview = _enhanced(temp_git_repo, "ARCHITECTURE.md", dry_run=True)

    item = _enhancement_item(preview)
    assert item["previewable"] is False and item["requires_individual_approval"] is True
    assert content_digest("# Generated\n") in item["step"]
    assert item["digest"] not in {i["digest"] for i in preview["plan"] if i is not item}
    assert not (temp_git_repo / "ARCHITECTURE.md").exists()
    stub_enhancer.assert_not_called()


def test_unapproved_enhancement_keeps_the_template_content_and_commits(stub_enhancer, temp_git_repo):
    from darnit.server.tools.git_operations import commit_remediation_changes_impl

    run_id = manifest.new_run_id()
    item = _enhancement_item(_enhanced(temp_git_repo, "ARCHITECTURE.md", dry_run=True))

    result = _enhanced_apply(temp_git_repo, "ARCHITECTURE.md", run_id)

    stub_enhancer.assert_not_called()
    assert result["enhanced"] is False
    assert result["enhancement_needs_approval"] == [item["digest"]]
    assert item["digest"] in {i["digest"] for i in result["plan"]}
    assert (temp_git_repo / "ARCHITECTURE.md").read_text(encoding="utf-8") == "# Generated\n"
    run = manifest.load_run("github.com/owner/repo", run_id)
    assert {f.path: f.after_digest for f in run.files} == {"ARCHITECTURE.md": content_digest("# Generated\n")}

    committed = commit_remediation_changes_impl(local_path=str(temp_git_repo), run_id=run_id, owner="owner", repo="repo")

    assert committed.startswith("Changes committed successfully"), committed
    shown = subprocess.run(
        ["git", "show", "HEAD:ARCHITECTURE.md"], cwd=temp_git_repo, capture_output=True, text=True, check=True
    ).stdout
    assert shown == "# Generated\n"


def test_llm_enhancement_of_a_created_file_is_recorded_and_committable(stub_enhancer, temp_git_repo):
    from darnit.server.tools.git_operations import commit_remediation_changes_impl

    run_id = manifest.new_run_id()
    item = _enhancement_item(_enhanced(temp_git_repo, "ARCHITECTURE.md", dry_run=True))

    result = _enhanced_apply(temp_git_repo, "ARCHITECTURE.md", run_id, approve=[item["digest"]])

    assert result["enhanced"] is True
    assert result["enhancement_needs_approval"] == []
    assert item["digest"] in {a["digest"] for a in result["approvals"]}
    assert (temp_git_repo / "ARCHITECTURE.md").read_text(encoding="utf-8") == "# Enriched\n"
    [created] = [c for c in result["file_changes"] if c["path"] == "ARCHITECTURE.md"]
    assert (created["action"], created["content"]) == ("create", "# Enriched\n")
    run = manifest.load_run("github.com/owner/repo", run_id)
    assert {f.path: f.after_digest for f in run.files} == {"ARCHITECTURE.md": content_digest("# Enriched\n")}

    committed = commit_remediation_changes_impl(local_path=str(temp_git_repo), run_id=run_id, owner="owner", repo="repo")

    assert committed.startswith("Changes committed successfully"), committed
    assert "ARCHITECTURE.md" in committed


def test_scheduled_file_create_paths_are_conservative():
    """Same-run links follow only file creates that this run will perform."""
    from darnit_baseline.remediation.orchestrator import _scheduled_file_create_paths

    framework = FrameworkConfig(
        metadata=FrameworkMetadata(name="Test", display_name="Test", version="1.0"),
        controls={
            "OSPS-GV-01.01": ControlConfig(
                name="Governance",
                description="Unconditional file_create is the first handler",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    handlers=[HandlerInvocation(handler="file_create", path="GOVERNANCE.md")],
                ),
            ),
            "OSPS-GV-01.02": ControlConfig(
                name="Maintainers",
                description="Conditional file_create is not guaranteed",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    handlers=[
                        HandlerInvocation(
                            handler="file_create",
                            path="MAINTAINERS.md",
                            when={"detected_ecosystem": "python"},
                        )
                    ],
                ),
            ),
            "OSPS-VM-05.02": ControlConfig(
                name="SCA",
                description="Conditional handler before a later file_create",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    strategy="first_match",
                    handlers=[
                        HandlerInvocation(handler="manual", when={"scan.app_kusari_inspector": "true"}),
                        HandlerInvocation(handler="file_create", path=".github/workflows/sca.yml"),
                    ],
                ),
            ),
            "OSPS-QA-00": ControlConfig(
                name="Unreachable",
                description="Unconditional non-create first, so the later file is uncertain",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    strategy="first_match",
                    handlers=[
                        HandlerInvocation(handler="manual"),
                        HandlerInvocation(handler="file_create", path="NOT-CREATED.md"),
                    ],
                ),
            ),
            "OSPS-ALL": ControlConfig(
                name="All",
                description="strategy all runs every unconditional file_create",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    strategy="all",
                    handlers=[
                        HandlerInvocation(handler="file_create", path="FILE-A.md"),
                        HandlerInvocation(
                            handler="file_create",
                            path="MAYBE.md",
                            when={"detected_ecosystem": "node"},
                        ),
                        HandlerInvocation(handler="file_create", path="FILE-B.md"),
                    ],
                ),
            ),
            "OSPS-HONOR": ControlConfig(
                name="Honored",
                description="Skipped because the claim is honored",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    handlers=[HandlerInvocation(handler="file_create", path="HONORED.md")],
                ),
            ),
        },
    )
    control_ids = [
        "OSPS-GV-01.01",
        "OSPS-GV-01.02",
        "OSPS-VM-05.02",
        "OSPS-QA-00",
        "OSPS-ALL",
        "OSPS-HONOR",
    ]

    paths = _scheduled_file_create_paths(framework, control_ids, skipped={"OSPS-HONOR"})

    assert "GOVERNANCE.md" in paths
    assert paths == {"GOVERNANCE.md", "FILE-A.md", "FILE-B.md"}
    assert ".github/workflows/sca.yml" not in paths
    assert "NOT-CREATED.md" not in paths
    assert "MAINTAINERS.md" not in paths
    assert "MAYBE.md" not in paths
    assert "HONORED.md" not in paths

    honored_alone = _scheduled_file_create_paths(framework, ["OSPS-HONOR"])
    assert honored_alone == {"HONORED.md"}


@patch("darnit_baseline.remediation.orchestrator._get_framework_config")
@patch("darnit_baseline.remediation.orchestrator.RemediationExecutor")
@patch("darnit.core.audit_cache.read_audit_cache")
@patch("darnit_baseline.remediation.orchestrator._preflight_context_check")
def test_fenced_json_omits_file_contents(
    mock_preflight,
    mock_read_cache,
    mock_executor_class,
    mock_get_framework,
    mock_framework,
    temp_git_repo,
):
    """Fenced JSON strips content from file_changes to fit within client limits (fixes #725)."""
    mock_get_framework.return_value = mock_framework
    mock_read_cache.return_value = {
        "results": [{"id": "OSPS-GV-01.01", "status": "FAIL"}]
    }
    mock_preflight.return_value = (True, [])

    fc = FileChange(path="GOVERNANCE.md", action="create", content="# Governance\nLarge content body here\n")
    item = PlanItem(control_id="OSPS-GV-01.01", step="file_create[0]", file_changes=[fc], previewable=True)
    mock_executor = mock_executor_class.return_value
    mock_executor.execute.return_value = RemediationResult(
        success=True,
        control_id="OSPS-GV-01.01",
        remediation_type="declarative",
        message="Created GOVERNANCE.md",
        dry_run=False,
        file_changes=[fc],
        plan=[item],
        details={"handlers": [{"handler": "file_create", "status": "pass"}]},
    )

    result_markdown = remediate_audit_findings(
        local_path=str(temp_git_repo),
        owner="test-owner",
        repo="test-repo",
        dry_run=False,
        enhance_with_llm=False,
    )

    blocks = re.findall(r"```json\n(.*?)\n```", result_markdown, re.DOTALL)
    assert blocks, "Expected fenced JSON block in output"
    raw_json = json.loads(blocks[-1])

    # In outcomes, file_changes must not contain 'content'
    outcomes = raw_json.get("outcomes", [])
    assert len(outcomes) == 1
    file_changes = outcomes[0].get("file_changes", [])
    assert len(file_changes) == 1
    assert "content" not in file_changes[0]
    assert file_changes[0]["path"] == "GOVERNANCE.md"
    assert file_changes[0]["action"] == "create"
    assert file_changes[0]["after_digest"] == fc.after_digest

    # Also test preview mode (dry_run=True)
    preview_markdown = remediate_audit_findings(
        local_path=str(temp_git_repo),
        owner="test-owner",
        repo="test-repo",
        dry_run=True,
        enhance_with_llm=False,
    )
    prev_blocks = re.findall(r"```json\n(.*?)\n```", preview_markdown, re.DOTALL)
    assert prev_blocks, "Expected fenced JSON block in preview output"
    prev_json = json.loads(prev_blocks[-1])
    plans = prev_json.get("plan", [])
    assert len(plans) == 1
    plan_fc = plans[0].get("file_changes", [])
    assert len(plan_fc) == 1
    assert "content" not in plan_fc[0]
    assert plan_fc[0]["path"] == "GOVERNANCE.md"
    assert plan_fc[0]["action"] == "create"
    assert plan_fc[0]["after_digest"] == fc.after_digest


# ---------------------------------------------------------
# Regression: scheduled_paths respects preflight (#1222)
# ---------------------------------------------------------


@patch("darnit_baseline.remediation.orchestrator._get_framework_config")
@patch("darnit.core.audit_cache.read_audit_cache")
@patch("darnit_baseline.remediation.orchestrator._preflight_context_check")
@patch("darnit_baseline.remediation.orchestrator._apply_control_remediation")
def test_preflight_blocked_control_paths_excluded_from_scheduled_paths(
    mock_apply,
    mock_preflight,
    mock_read_cache,
    mock_get_framework,
    temp_git_repo,
):
    """Preflight-blocked controls must not contribute their ``file_create``
    paths to ``scheduled_paths``.

    Downstream the scan uses ``scheduled_paths`` to treat about-to-be-written
    files as present, so a leaked path makes templates (SUPPORT.md's
    ``scan.security_policy_link``, the Security Assessment doc's
    ``scan.security_policy_link_from_docs``) emit links to files the same
    run has already decided to skip for missing confirmation (#1222).
    """
    # Two remediable controls: one ready, one blocked by the preflight.
    framework = FrameworkConfig(
        metadata=FrameworkMetadata(name="Test", display_name="Test", version="1.0"),
        controls={
            "C-READY": ControlConfig(
                name="Ready control",
                description="Writes SUPPORT.md",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    type="declarative",
                    strategy="first_match",
                    handlers=[HandlerInvocation(handler="file_create", path="SUPPORT.md", template="t")],
                ),
            ),
            "C-BLOCKED": ControlConfig(
                name="Blocked control",
                description="Writes SECURITY.md",
                level=1,
                passes=[],
                remediation=RemediationConfig(
                    type="declarative",
                    strategy="first_match",
                    handlers=[HandlerInvocation(handler="file_create", path="SECURITY.md", template="t")],
                ),
            ),
        },
        templates={"t": TemplateConfig(content="unused in this test\n")},
    )
    mock_get_framework.return_value = framework

    mock_read_cache.return_value = {
        "results": [
            {"id": "C-READY", "status": "FAIL"},
            {"id": "C-BLOCKED", "status": "FAIL"},
        ]
    }

    # Preflight blocks C-BLOCKED for a missing context key.
    mock_preflight.return_value = (
        False,
        {
            "missing_context": ["security_contact"],
            "key_to_controls": {"security_contact": ["C-BLOCKED"]},
            "prompts": ["Please confirm security_contact."],
            "auto_detected": {},
            "candidates": {},
        },
    )

    # Spy: record the scheduled_paths each per-control invocation sees.
    seen_paths: list[set[str]] = []

    def record(control_id, **kwargs):
        seen_paths.append(set(kwargs.get("scheduled_paths") or ()))
        return {
            "control_id": control_id,
            "status": "would_apply",
            "description": control_id,
            "controls": [control_id],
            "plan": [],
        }

    mock_apply.side_effect = record

    remediate_audit_findings(
        local_path=str(temp_git_repo),
        owner="test-owner",
        repo="test-repo",
        dry_run=True,
    )

    assert seen_paths, "Expected _apply_control_remediation to be invoked at least once"
    scheduled = seen_paths[0]
    assert "SUPPORT.md" in scheduled, (
        "Ready control's file_create path should be scheduled: "
        f"got {scheduled!r}"
    )
    assert "SECURITY.md" not in scheduled, (
        "Preflight-blocked control's file_create path must not be scheduled "
        f"(#1222): got {scheduled!r}"
    )
    # Every per-control invocation sees the same scheduled_paths set the
    # orchestrator computed once; make sure the leak doesn't reappear later.
    for later in seen_paths[1:]:
        assert "SECURITY.md" not in later, (
            f"Blocked path leaked in a later invocation: {later!r}"
        )

# ---------------------------------------------------------
# Regression: templates waiting on confirmation (#1222)
# ---------------------------------------------------------


class _Resolved:
    """Stand-in for ``ResolvedContext`` with fixed usable and unusable keys."""

    def __init__(self, usable=None, unusable=()):
        self.definitions = {}
        self._usable = dict(usable or {})
        self._unusable = list(unusable)

    def usable(self):
        return dict(self._usable)

    def unusable_keys(self):
        return list(self._unusable)


def test_template_context_keys_finds_attribute_and_item_reads():
    from darnit_baseline.remediation.orchestrator import _template_context_keys

    content = (
        "<% if context.security_contact %>mail << context.security_contact >><% endif %>\n"
        "<< context['maintainers'] >> << scan.security_policy_link >> << project.name >>\n"
    )
    assert _template_context_keys(content) == {"security_contact", "maintainers"}


def test_template_context_keys_ignores_broken_template():
    from darnit_baseline.remediation.orchestrator import _template_context_keys

    assert _template_context_keys("<% if %>") == set()


@pytest.mark.parametrize(
    "usable, expected",
    [
        ({}, {"SUPPORT.md"}),
        ({"security_contact": "security@acme.example"}, {"SUPPORT.md", "SECURITY.md"}),
    ],
    ids=["contact-unconfirmed", "contact-confirmed"],
)
def test_security_md_scheduled_only_when_contact_is_usable(temp_git_repo, usable, expected):
    """The shipped SECURITY.md template reads ``context.security_contact``.

    Without a usable contact it stops with "confirmation required" when it
    renders, so SECURITY.md must not be scheduled and SUPPORT.md must not
    link it (#1222). With a confirmed contact it is written and scheduled.
    """
    from darnit_baseline.remediation.orchestrator import (
        _get_framework_config,
        _reads_unconfirmed_context,
        _scheduled_file_create_paths,
    )

    framework = _get_framework_config()
    resolved = _Resolved(usable=usable, unusable=[] if usable else ["security_contact"])
    with patch("darnit.context.auto_detect.collect_auto_context", return_value={}):
        uncertain = _reads_unconfirmed_context(framework, str(temp_git_repo), "acme", "widget", resolved)

    scheduled = _scheduled_file_create_paths(framework, ["OSPS-VM-02.01", "OSPS-DO-03.01"], uncertain=uncertain)
    assert scheduled & {"SUPPORT.md", "SECURITY.md"} == expected
