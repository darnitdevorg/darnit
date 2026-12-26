"""Plan/apply protocol and the executor as single writer (feature 043, research R6, T008)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from darnit.config.framework_schema import (
    HandlerInvocation,
    ProjectUpdateRemediationConfig,
    RemediationConfig,
    TemplateConfig,
)
from darnit.remediation import manifest
from darnit.remediation.executor import RemediationExecutor
from darnit.remediation.plan import FileChange, content_digest
from darnit.sieve.handler_registry import HandlerResult, HandlerResultStatus, get_sieve_handler_registry
from tests.conftest_helpers import snapshot

OWNER, REPO = "example-org", "example"
IDENTITY = f"github.com/{OWNER}/{REPO}"

WORKFLOW = "name: ci\non:\n  push:\n\njobs:\n  build:\n    runs-on: ubuntu-latest\n"


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data" / "darnit"
    monkeypatch.setattr(manifest, "user_data_root", lambda: root)
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    (path / ".github" / "workflows").mkdir(parents=True)
    (path / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW, encoding="utf-8")
    (path / ".github" / "workflows" / "done.yml").write_text("on: push\npermissions: {}\n", encoding="utf-8")
    (path / "EXISTING.md").write_text("mine\n", encoding="utf-8")
    return path


def _executor(repo: Path, **kwargs) -> RemediationExecutor:
    return RemediationExecutor(local_path=str(repo), owner=OWNER, repo=REPO, **kwargs)


def _config(*handlers: HandlerInvocation, **kwargs) -> RemediationConfig:
    return RemediationConfig(handlers=list(handlers), **kwargs)


FILE_CREATE = HandlerInvocation(handler="file_create", path="SECURITY.md", content="# Security\n")
YAML_INJECT = HandlerInvocation(handler="yaml_inject", files=".github/workflows/*.yml", key="permissions", value="{}")
PROJECT_UPDATE = HandlerInvocation(handler="project_update", updates={"security.policy.path": "SECURITY.md"})


@pytest.fixture
def side_effect_handler() -> Iterator[list[str]]:
    """A plugin remediation handler that registers without ``supports_plan``."""
    calls: list[str] = []
    registry = get_sieve_handler_registry()

    def _handler(config, context):
        calls.append(context.mode)
        return HandlerResult(status=HandlerResultStatus.PASS, message="ran")

    registry.register("_side_effect", "deterministic", _handler)
    yield calls
    registry._handlers.pop("_side_effect", None)


@pytest.mark.unit
class TestPlanMode:
    @pytest.mark.parametrize("invocation", [FILE_CREATE, YAML_INJECT, PROJECT_UPDATE], ids=lambda i: i.handler)
    def test_handlers_return_file_changes_and_write_nothing(
        self, repo: Path, data_root: Path, invocation: HandlerInvocation
    ) -> None:
        before = snapshot(repo)

        result = _executor(repo).execute("C-1", _config(invocation), dry_run=True)

        assert snapshot(repo) == before
        assert result.success
        assert result.dry_run
        assert [item.previewable for item in result.plan] == [True]
        changes = result.plan[0].file_changes
        assert changes and any(c.changes for c in changes)
        assert all(isinstance(c, FileChange) for c in changes)
        assert not result.changed
        assert not data_root.exists(), "a preview writes no manifest"

    def test_file_create_plan_carries_the_content(self, repo: Path, data_root: Path) -> None:
        result = _executor(repo).execute("C-1", _config(FILE_CREATE), dry_run=True)

        assert result.plan[0].file_changes == [FileChange(path="SECURITY.md", action="create", content="# Security\n")]

    def test_yaml_inject_honors_preview(self, repo: Path, data_root: Path) -> None:
        result = _executor(repo).execute("C-1", _config(YAML_INJECT), dry_run=True)

        by_path = {c.path: c for c in result.plan[0].file_changes}
        assert by_path[".github/workflows/ci.yml"].action == "modify"
        assert "permissions: {}" in by_path[".github/workflows/ci.yml"].content
        assert by_path[".github/workflows/ci.yml"].before_digest == content_digest(WORKFLOW)
        assert by_path[".github/workflows/done.yml"].action == "none"
        assert by_path[".github/workflows/done.yml"].reason == "already_exists"
        assert (repo / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8") == WORKFLOW

    def test_plan_without_plan_support_is_not_previewable_and_not_run(
        self, repo: Path, data_root: Path, side_effect_handler: list[str]
    ) -> None:
        result = _executor(repo).execute(
            "C-1", _config(HandlerInvocation(handler="_side_effect"), FILE_CREATE), dry_run=True
        )

        assert side_effect_handler == []
        assert [(item.step, item.previewable) for item in result.plan] == [
            ("_side_effect[0]", False),
            ("file_create[1]", True),
        ]
        assert result.plan[0].requires_individual_approval

    def test_exec_is_listed_with_its_command(self, repo: Path, data_root: Path) -> None:
        exec_step = HandlerInvocation(handler="exec", command=["zizmor", "--fix", "."])

        result = _executor(repo).execute("C-1", _config(exec_step), dry_run=True)

        assert result.plan[0].previewable is False
        assert result.plan[0].commands == [["zizmor", "--fix", "."]]

    def test_file_create_on_an_existing_file_changes_nothing(self, repo: Path, data_root: Path) -> None:
        step = HandlerInvocation(handler="file_create", path="EXISTING.md", content="theirs\n")

        result = _executor(repo).execute("C-1", _config(step), dry_run=True)

        [change] = result.plan[0].file_changes
        assert (change.action, change.reason) == ("none", "already_exists")

    def test_when_not_met_is_reported(self, repo: Path, data_root: Path) -> None:
        step = HandlerInvocation(handler="file_create", path="GO.md", content="go\n", when={"primary_language": "go"})
        executor = RemediationExecutor(
            local_path=str(repo), owner=OWNER, repo=REPO, context_values={"primary_language": "python"}
        )

        result = executor.execute("C-1", _config(step), dry_run=True)

        [change] = result.plan[0].file_changes
        assert (change.path, change.action, change.reason) == ("GO.md", "none", "when_not_met")
        assert result.details["handlers"] == []

    def test_plan_digests_are_stable(self, repo: Path, data_root: Path) -> None:
        first = _executor(repo).execute("C-1", _config(FILE_CREATE, YAML_INJECT), dry_run=True)
        second = _executor(repo).execute("C-1", _config(FILE_CREATE, YAML_INJECT), dry_run=True)

        assert [i.digest for i in first.plan] == [i.digest for i in second.plan]

    def test_unsafe_remediation_requires_individual_approval(self, repo: Path, data_root: Path) -> None:
        result = _executor(repo).execute("C-1", _config(FILE_CREATE, safe=False), dry_run=True)

        assert result.plan[0].requires_individual_approval


@pytest.mark.unit
class TestApplyMode:
    @pytest.mark.parametrize("invocation", [FILE_CREATE, YAML_INJECT, PROJECT_UPDATE], ids=lambda i: i.handler)
    def test_writes_exactly_the_planned_changes_and_records_them(
        self, repo: Path, data_root: Path, invocation: HandlerInvocation
    ) -> None:
        planned = _executor(repo).execute("C-1", _config(invocation), dry_run=True)
        expected = {c.path: c.content for item in planned.plan for c in item.file_changes if c.changes}
        before = snapshot(repo)

        result = _executor(repo).execute("C-1", _config(invocation), dry_run=False)

        assert result.success
        assert result.changed
        assert {c.path: c.content for c in result.file_changes if c.changes} == expected
        for path, content in expected.items():
            assert (repo / path).read_text(encoding="utf-8") == content
        after = snapshot(repo)
        touched = {p for p in after if before.get(p) != after[p] and after[p] is not None}
        assert touched == set(expected)

        run = manifest.load_run(IDENTITY, result.run_id, checkout=repo)
        assert run is not None
        assert {f.path: f.after_digest for f in run.files} == {
            path: content_digest(content) for path, content in expected.items()
        }

    def test_one_run_per_executor(self, repo: Path, data_root: Path) -> None:
        executor = _executor(repo)
        first = executor.execute("C-1", _config(FILE_CREATE), dry_run=False)
        second = executor.execute(
            "C-2", _config(HandlerInvocation(handler="file_create", path="B.md", content="b\n")), dry_run=False
        )

        assert first.run_id == second.run_id
        run = manifest.load_run(IDENTITY, first.run_id, checkout=repo)
        assert run is not None
        assert [f.path for f in run.files] == ["SECURITY.md", "B.md"]

    def test_existing_file_is_unchanged_and_not_counted(self, repo: Path, data_root: Path) -> None:
        step = HandlerInvocation(handler="file_create", path="EXISTING.md", content="theirs\n")

        result = _executor(repo).execute("C-1", _config(step), dry_run=False)

        assert result.success
        assert not result.changed
        [change] = result.file_changes
        assert (change.action, change.reason) == ("none", "already_exists")
        assert (repo / "EXISTING.md").read_text(encoding="utf-8") == "mine\n"
        assert result.run_id is None
        assert not data_root.exists()

    def test_handler_without_plan_support_runs_in_apply_when_individually_approved(
        self, repo: Path, data_root: Path, side_effect_handler: list[str]
    ) -> None:
        # FR-023 (043 US5) replaced running it in every apply: it now runs only with its own digest.
        config = _config(HandlerInvocation(handler="_side_effect"))
        preview = _executor(repo).execute("C-1", config, dry_run=True)

        result = RemediationExecutor(
            local_path=str(repo), owner=OWNER, repo=REPO, approvals=[preview.plan[0].digest]
        ).execute("C-1", config, dry_run=False)

        assert side_effect_handler == ["apply"]
        assert result.success
        assert not result.changed

    def test_inconclusive_is_not_a_change(self, repo: Path, data_root: Path) -> None:
        result = _executor(repo).execute(
            "C-1", _config(HandlerInvocation(handler="manual", steps=["Do it"])), dry_run=False
        )

        assert result.success
        assert not result.changed

    def test_error_is_not_a_change(self, repo: Path, data_root: Path) -> None:
        result = _executor(repo).execute(
            "C-1", _config(HandlerInvocation(handler="file_create", path="NO_CONTENT.md")), dry_run=False
        )

        assert not result.success
        assert not result.changed
        assert not (repo / "NO_CONTENT.md").exists()

    def test_file_changes_of_a_non_passing_step_are_not_written(self, repo: Path, data_root: Path) -> None:
        registry = get_sieve_handler_registry()

        def _handler(config, context):
            change = FileChange(path="LEAK.md", action="create", content="x")
            return HandlerResult(
                status=HandlerResultStatus.INCONCLUSIVE,
                message="unsure",
                evidence={"file_changes": [change.model_dump(mode="json")]},
            )

        registry.register("_unsure", "deterministic", _handler, supports_plan=True)
        try:
            result = _executor(repo).execute("C-1", _config(HandlerInvocation(handler="_unsure")), dry_run=False)
        finally:
            registry._handlers.pop("_unsure", None)

        assert not (repo / "LEAK.md").exists()
        assert not result.changed

    def test_modify_is_refused_when_the_file_changed_since_planning(self, repo: Path, data_root: Path) -> None:
        registry = get_sieve_handler_registry()
        stale = FileChange(
            path="EXISTING.md", action="modify", content="new\n", before_digest=content_digest("other\n")
        )

        def _handler(config, context):
            return HandlerResult(
                status=HandlerResultStatus.PASS, message="ok", evidence={"file_changes": [stale.model_dump()]}
            )

        registry.register("_stale", "deterministic", _handler, supports_plan=True)
        try:
            result = _executor(repo).execute("C-1", _config(HandlerInvocation(handler="_stale")), dry_run=False)
        finally:
            registry._handlers.pop("_stale", None)

        assert not result.success
        assert not result.changed
        assert (repo / "EXISTING.md").read_text(encoding="utf-8") == "mine\n"

    def test_checkout_without_identity_records_under_a_local_identity(self, repo: Path, data_root: Path) -> None:
        executor = RemediationExecutor(local_path=str(repo), owner="", repo="")
        executor.owner = executor.repo = None

        result = executor.execute("C-1", _config(FILE_CREATE), dry_run=False)

        assert result.changed
        identity = manifest.repository_identity(repo)
        assert identity.startswith(f"{manifest.LOCAL_HOST}/checkout/")
        run = manifest.load_run(identity, result.run_id, checkout=repo)
        assert run is not None
        assert [f.path for f in run.files] == ["SECURITY.md"]

    def test_config_project_update_is_written_by_the_executor(self, repo: Path, data_root: Path) -> None:
        config = _config(
            FILE_CREATE, project_update=ProjectUpdateRemediationConfig(set={"security.policy.path": "SECURITY.md"})
        )

        planned = _executor(repo).execute("C-1", config, dry_run=True)
        assert not (repo / ".project").exists()
        assert "would set" in planned.details["project_update"]

        result = _executor(repo).execute("C-1", config, dry_run=False)

        assert result.details["project_update"] == "applied"
        run = manifest.load_run(IDENTITY, result.run_id, checkout=repo)
        assert run is not None
        assert {f.path for f in run.files} == {"SECURITY.md", ".project/project.yaml"}

    def test_confirmation_is_checked_before_any_write(self, repo: Path, data_root: Path) -> None:
        from darnit.config.framework_schema import TemplateConfig

        executor = RemediationExecutor(
            local_path=str(repo),
            owner=OWNER,
            repo=REPO,
            templates={"needs": TemplateConfig(content="<< context.maintainers >>\n")},
            unconfirmed_keys=["maintainers"],
        )
        config = _config(
            HandlerInvocation(handler="file_create", path="FIRST.md", content="first\n"),
            HandlerInvocation(handler="file_create", path="SECOND.md", template="needs"),
        )

        result = executor.execute("C-1", config, dry_run=False)

        assert result.confirmation_required == "maintainers"
        assert not (repo / "FIRST.md").exists()
        assert not data_root.exists()


PROJECT = ".project/project.yaml"
_BASE = {PROJECT: "name: repo\n", "NOTES.md": "mine\n", ".github/workflows/ci.yml": WORKFLOW}
_USER_EDIT = "# work in progress\n"
_DIRTY_TARGETS = {
    "file_create": (
        _config(HandlerInvocation(handler="file_create", path="NOTES.md", content="# Notes\n", overwrite=True)),
        "NOTES.md",
    ),
    "yaml_inject": (_config(YAML_INJECT), ".github/workflows/ci.yml"),
    "project_update": (_config(PROJECT_UPDATE), PROJECT),
    "project_reference": (
        _config(
            HandlerInvocation(
                handler="file_create", path="SECURITY.md", content="# Security\n", project_reference="security.policy"
            )
        ),
        PROJECT,
    ),
    "config_project_update": (
        _config(
            FILE_CREATE, project_update=ProjectUpdateRemediationConfig(set={"security.policy.path": "SECURITY.md"})
        ),
        PROJECT,
    ),
}


def _git(repo: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.mark.unit
class TestUserChangesInPreview:
    """FR-021, FR-011: the preview runs the apply's uncommitted-user-changes check (T055d)."""

    @pytest.fixture
    def git_repo(self, tmp_path: Path, request: pytest.FixtureRequest) -> tuple[Path, str]:
        config_name, state = request.param
        _config_, target = _DIRTY_TARGETS[config_name]
        path = tmp_path / "git-repo"
        path.mkdir()
        _git(path, "init", "-q")
        for relative, text in _BASE.items():
            if state == "untracked" and relative == target:
                continue
            (path / relative).parent.mkdir(parents=True, exist_ok=True)
            (path / relative).write_text(text, encoding="utf-8")
        _git(path, "add", "-A")
        _git(path, "commit", "-q", "-m", "init")
        (path / target).parent.mkdir(parents=True, exist_ok=True)
        (path / target).write_text(_BASE[target] + _USER_EDIT, encoding="utf-8")
        return path, config_name

    @pytest.mark.parametrize(
        "git_repo",
        [(name, state) for name in _DIRTY_TARGETS for state in ("untracked", "modified")],
        ids=lambda p: f"{p[0]}-{p[1]}",
        indirect=True,
    )
    def test_preview_and_apply_list_the_same_changes(self, git_repo: tuple[Path, str], data_root: Path) -> None:
        repo, config_name = git_repo
        config, target = _DIRTY_TARGETS[config_name]
        user_text = (repo / target).read_text(encoding="utf-8")

        preview = _executor(repo).execute("C-1", config, dry_run=True)
        applied = _executor(repo).execute("C-1", config, dry_run=False)

        def listed(result) -> list[tuple[str, str, str | None]]:
            return [(c.path, c.action, c.reason) for c in result.file_changes]

        assert (target, "none", "user_changes_present") in listed(preview)
        assert listed(preview) == listed(applied)
        assert [h.get("project_reference") for h in preview.details["handlers"]] == [
            h.get("project_reference") for h in applied.details["handlers"]
        ]
        assert (repo / target).read_text(encoding="utf-8") == user_text

    def test_outside_a_git_repository_nothing_is_a_user_change(self, repo: Path, data_root: Path) -> None:
        config, _target = _DIRTY_TARGETS["project_reference"]

        preview = _executor(repo).execute("C-1", config, dry_run=True)

        assert [(c.path, c.action) for c in preview.file_changes] == [("SECURITY.md", "create"), (PROJECT, "create")]


@pytest.mark.unit
class TestApproveItem:
    """An item a caller adds to a remediation runs only on its own approval (framework-design 4.3, 15.3)."""

    @staticmethod
    def _item():
        from darnit.remediation.plan import PlanItem

        return PlanItem(
            control_id="C-1", step="llm_enhance[A.md] of sha256:x", previewable=False, requires_individual_approval=True
        )

    def test_unapproved_without_an_approver(self, repo: Path) -> None:
        executor = RemediationExecutor(local_path=str(repo), owner=OWNER, repo=REPO)

        assert executor.approve_item(self._item()) is None

    def test_approved_by_its_digest(self, repo: Path) -> None:
        item = self._item()
        executor = RemediationExecutor(local_path=str(repo), owner=OWNER, repo=REPO, approvals=[item.digest])

        approval = executor.approve_item(item)

        assert approval is not None and approval.digest == item.digest

    @pytest.mark.parametrize("answer", [True, False])
    def test_item_approver_is_asked(self, repo: Path, answer: bool) -> None:
        asked: list[list[str]] = []

        def approver(item, reasons) -> bool:
            asked.append(list(reasons))
            return answer

        executor = RemediationExecutor(local_path=str(repo), owner=OWNER, repo=REPO, item_approver=approver)

        approval = executor.approve_item(self._item())

        assert asked == [["it cannot be previewed exactly"]]
        assert (approval is not None) is answer


class TestOneCreationPerPath:
    """Three controls plan the same new file; the apply writes it once (#755).

    The preview must say so: the first control creates the path, the later
    ones report ``created_by_other_control`` naming it, in preview and apply
    alike, so the plan items carry the same digest in both.
    """

    SUPPORT_A = HandlerInvocation(handler="file_create", path="SUPPORT.md", content="# Support\n")
    SUPPORT_B = HandlerInvocation(handler="file_create", path="SUPPORT.md", content="# Support scope\n")
    SUPPORT_C = HandlerInvocation(handler="file_create", path="SUPPORT.md", content="# End of support\n")

    def _run(self, repo: Path, dry_run: bool) -> dict[str, list[FileChange]]:
        executor = _executor(repo)
        out = {}
        for control, inv in (("DO-03", self.SUPPORT_A), ("DO-04", self.SUPPORT_B), ("DO-05", self.SUPPORT_C)):
            result = executor.execute(control, _config(inv), dry_run=dry_run)
            assert result.success, result.message
            out[control] = [c for item in result.plan for c in item.file_changes] if dry_run else result.file_changes
            out[f"{control}:digest"] = [item.digest for item in result.plan]
        return out

    def test_preview_names_the_creating_control(self, repo: Path, data_root: Path) -> None:
        before = snapshot(repo)
        out = self._run(repo, dry_run=True)
        assert snapshot(repo) == before
        assert [c.action for c in out["DO-03"]] == ["create"]
        for later in ("DO-04", "DO-05"):
            [c] = out[later]
            assert (c.action, c.reason, c.created_by) == ("none", "created_by_other_control", "DO-03")
            assert c.content is None

    def test_apply_writes_once_and_reports_the_same_plan(self, repo: Path, data_root: Path) -> None:
        preview = self._run(repo, dry_run=True)
        applied = self._run(repo, dry_run=False)
        assert (repo / "SUPPORT.md").read_text(encoding="utf-8") == "# Support\n"
        assert [c.action for c in applied["DO-03"]] == ["create"]
        for later in ("DO-04", "DO-05"):
            [c] = applied[later]
            assert (c.action, c.reason, c.created_by) == ("none", "created_by_other_control", "DO-03")
            # The apply recomputes each control's plan; it must match what the person approved in the preview.
            assert applied[f"{later}:digest"] == preview[f"{later}:digest"]

    def test_a_control_that_did_not_write_does_not_keep_the_claim(self, repo: Path, data_root: Path) -> None:
        """If the claimer's write is refused, the next control's create goes through and claims the path."""
        executor = _executor(repo)
        (repo / "SUPPORT.md").write_text("theirs\n", encoding="utf-8")
        first = executor.execute("DO-03", _config(self.SUPPORT_A), dry_run=False)
        [c] = first.file_changes
        assert (c.action, c.reason) == ("none", "already_exists")  # the file was there before this run
        (repo / "SUPPORT.md").unlink()
        second = executor.execute("DO-04", _config(self.SUPPORT_B), dry_run=False)
        [c] = second.file_changes
        assert c.action == "create" and (repo / "SUPPORT.md").read_text(encoding="utf-8") == "# Support scope\n"

    def test_the_same_control_may_plan_its_own_path_twice(self, repo: Path, data_root: Path) -> None:
        """Two steps of one control on one path are that control's business, not a cross-control claim."""
        result = _executor(repo).execute("DO-03", _config(self.SUPPORT_A, self.SUPPORT_B), dry_run=True)
        actions = [c.action for item in result.plan for c in item.file_changes]
        assert actions == ["create", "create"]


def test_run_output_names_the_creating_control() -> None:
    """`darnit run` prints the control that creates the path, not a bare reason code (#755)."""
    from darnit.cli import _remediation_lines

    results = [
        {
            "control_id": "OSPS-DO-04.01",
            "plan": [
                {
                    "step": "file_create[0]",
                    "file_changes": [
                        {
                            "path": "SUPPORT.md",
                            "action": "none",
                            "reason": "created_by_other_control",
                            "created_by": "OSPS-DO-03.01",
                        }
                    ],
                    "commands": [],
                    "previewable": True,
                    "requires_individual_approval": False,
                    "digest": "d",
                }
            ],
        }
    ]
    lines = _remediation_lines(results, applied=False)
    assert any(line.strip() == "SUPPORT.md: not written (created by OSPS-DO-03.01)" for line in lines), lines
    results[0]["file_changes"] = results[0]["plan"][0]["file_changes"]
    lines = _remediation_lines(results, applied=True)
    assert any(line.strip() == "SUPPORT.md: not written (created by OSPS-DO-03.01)" for line in lines), lines


def test_run_preview_shows_a_template_error(repo: Path) -> None:
    """`darnit run` without --apply says why a broken template's remediation will not run (#152)."""
    from darnit.cli import _remediation_lines

    executor = RemediationExecutor(local_path=str(repo), templates={"t": TemplateConfig(content="<< REOP >>\n")})
    config = RemediationConfig(handlers=[HandlerInvocation(handler="file_create", path="OUT.md", template="t")])
    result = executor.execute("C-1", config, dry_run=True)

    lines = _remediation_lines(
        [{"control_id": "C-1", "success": result.success, "message": result.message, "details": result.details}],
        applied=False,
    )

    assert any(line.strip().startswith("error: template 't': uses an undefined variable") for line in lines), lines


def _run_lines(result, applied: bool) -> list[str]:
    from darnit.cli import _remediation_lines

    row = {"control_id": "C-1", "success": result.success, "message": result.message, "details": result.details}
    return [line.strip() for line in _remediation_lines([row], applied=applied)]


@pytest.mark.parametrize("applied", [False, True])
def test_run_output_says_a_remediation_needs_a_confirmation(repo: Path, applied: bool) -> None:
    """`darnit run` says why a remediation that reads an unconfirmed key did nothing, in preview too (#1227)."""
    executor = RemediationExecutor(
        local_path=str(repo),
        templates={"t": TemplateConfig(content="<< context.security_contact >>\n")},
        unconfirmed_keys={"security_contact"},
    )
    config = RemediationConfig(handlers=[HandlerInvocation(handler="file_create", path="SECURITY.md", template="t")])
    result = executor.execute("C-1", config, dry_run=not applied)

    assert result.success is False
    assert "not done: confirmation required: security_contact" in _run_lines(result, applied)


@pytest.mark.parametrize("applied", [False, True])
def test_run_output_lists_the_steps_of_a_manual_remediation(repo: Path, applied: bool) -> None:
    """A manual remediation reports its steps (framework-design.md 15.4), in preview and apply (#1227)."""
    executor = RemediationExecutor(local_path=str(repo))
    config = RemediationConfig(
        handlers=[HandlerInvocation(handler="manual", steps=["Declare dependencies", "Commit a lockfile"])]
    )
    result = executor.execute("C-1", config, dry_run=not applied)

    lines = _run_lines(result, applied)
    assert lines[1:] == ["manual: Declare dependencies", "manual: Commit a lockfile"], lines


def test_run_preview_of_a_ready_remediation_says_nothing_is_missing(repo: Path) -> None:
    """A previewed remediation that will run gets no "not done" line (#1227)."""
    executor = RemediationExecutor(local_path=str(repo))
    config = RemediationConfig(handlers=[HandlerInvocation(handler="file_create", path="OUT.md", content="x\n")])
    result = executor.execute("C-1", config, dry_run=True)

    assert result.success is True
    assert not any(line.startswith("not done") for line in _run_lines(result, applied=False))


def test_every_report_names_the_creating_control():
    """The MCP preview (what a person approves from), the approval text and the CLI all say
    `not written (created by OSPS-DO-03.01)`, not the bare reason code (review of #758)."""
    from darnit.remediation.plan import PlanItem
    from darnit.remediation.platform.policy import describe_plan_item
    from darnit_baseline.remediation.orchestrator import _file_lines as mcp_file_lines

    change = FileChange(path="SUPPORT.md", action="none", reason="created_by_other_control", created_by="OSPS-DO-03.01")
    assert change.not_written_because() == "created by OSPS-DO-03.01"
    assert mcp_file_lines([change], preview=True) == ["- `SUPPORT.md`: not written (created by OSPS-DO-03.01)"]
    assert mcp_file_lines([change], preview=False) == ["- `SUPPORT.md`: not written (created by OSPS-DO-03.01)"]
    item = PlanItem(
        control_id="OSPS-DO-04.01", step="file_create[0]", file_changes=[change], commands=[], previewable=True
    )
    assert "  SUPPORT.md: not written (created by OSPS-DO-03.01)" in describe_plan_item(item, [])
    plain = FileChange(path="SUPPORT.md", action="none", reason="already_exists")
    assert plain.not_written_because() == "already_exists"


def test_preview_and_apply_reports_name_planned_deletions() -> None:
    from darnit.cli import _remediation_lines
    from darnit_baseline.remediation.orchestrator import _file_lines

    deleted = FileChange(path="findings/old.md", action="delete", before_digest="sha256:" + "0" * 64)
    item: dict[str, Any] = {
        "step": "generate_threat_model[0]",
        "file_changes": [deleted.model_dump(mode="json")],
        "commands": [],
        "previewable": True,
        "requires_individual_approval": False,
        "digest": "plan",
    }
    result: dict[str, Any] = {"control_id": "OSPS-SA-03.02", "plan": [item]}

    assert "    delete findings/old.md" in _remediation_lines([result], applied=False)
    result["file_changes"] = item["file_changes"]
    assert "    deleted findings/old.md" in _remediation_lines([result], applied=True)
    assert _file_lines([deleted], preview=True) == ["- `findings/old.md`: would be deleted"]
    assert _file_lines([deleted], preview=False) == ["- `findings/old.md`: deleted"]


@pytest.mark.unit
class TestRefuseChangedPreview:
    """Apply refuses previewable items whose fresh plan differs from the approved preview."""

    def test_executor_with_unapproved_or_diverged_digest_refuses(self, repo: Path) -> None:
        cfg1 = _config(HandlerInvocation(handler="file_create", path="TEST.md", content="v1\n"))
        cfg2 = _config(HandlerInvocation(handler="file_create", path="TEST.md", content="v2\n"))

        preview = _executor(repo).execute("C-1", cfg1, dry_run=True)
        approved_digest = preview.plan[0].digest

        executor = _executor(repo)
        applied = executor.execute("C-1", cfg2, dry_run=False, approve=[approved_digest])
        assert applied.success is False
        assert applied.refused == [applied.plan[0].digest]
        assert "differs from approved preview" in applied.message
        assert not (repo / "TEST.md").exists()

    def test_executor_with_matching_approved_digest_succeeds(self, repo: Path) -> None:
        cfg = _config(HandlerInvocation(handler="file_create", path="TEST.md", content="v1\n"))
        preview = _executor(repo).execute("C-1", cfg, dry_run=True)
        approved_digest = preview.plan[0].digest

        executor = _executor(repo)
        applied = executor.execute("C-1", cfg, dry_run=False, approve=[approved_digest])
        assert applied.success is True
        assert applied.refused == []
        assert (repo / "TEST.md").read_text(encoding="utf-8") == "v1\n"

    def test_scratch_tree_preview_accumulates_writes_without_touching_repo(self, repo: Path, tmp_path: Path) -> None:
        """In preview mode, a scratch path accumulates planned writes so later controls see them."""
        scratch = tmp_path / "scratch"
        scratch.mkdir()

        cfg1 = _config(HandlerInvocation(handler="file_create", path="FIRST.md", content="# First\n"))
        cfg2 = _config(HandlerInvocation(handler="file_create", path="SECOND.md", content="# Second\n"))

        exec1 = _executor(repo, scratch_path=str(scratch))
        prev1 = exec1.execute("C-1", cfg1, dry_run=True)
        assert prev1.success is True
        assert (scratch / "FIRST.md").read_text(encoding="utf-8") == "# First\n"
        assert not (repo / "FIRST.md").exists()

        exec2 = _executor(repo, scratch_path=str(scratch))
        prev2 = exec2.execute("C-2", cfg2, dry_run=True)
        assert prev2.success is True
        assert (scratch / "SECOND.md").read_text(encoding="utf-8") == "# Second\n"
        assert not (repo / "SECOND.md").exists()

    def test_item_whose_fresh_plan_writes_nothing_is_never_stale(self, repo: Path) -> None:
        """An item whose fresh plan has all action none cannot write unpreviewed content."""
        (repo / "EXISTING.md").write_text("# Existing\n", encoding="utf-8")
        cfg = _config(HandlerInvocation(handler="file_create", path="EXISTING.md", content="# New\n"))

        executor = _executor(repo)
        applied = executor.execute("C-1", cfg, dry_run=False, approve=["other_digest"])
        assert applied.refused == []
        assert applied.success is True

    def test_enhancement_digest_does_not_approve_file_create(self, repo: Path) -> None:
        """Approving only an llm_enhance digest must not approve the underlying file creation."""
        from darnit.remediation.plan import PlanItem

        cfg = _config(HandlerInvocation(handler="file_create", path="TEST.md", content="v1\n"))
        preview = _executor(repo).execute("C-1", cfg, dry_run=True)
        after_digest = preview.plan[0].file_changes[0].after_digest
        assert after_digest

        enhancement_digest = PlanItem(
            control_id="C-1",
            step=f"llm_enhance[TEST.md] of {after_digest}",
            previewable=False,
            requires_individual_approval=True,
        ).digest

        executor = _executor(repo)
        applied = executor.execute("C-1", cfg, dry_run=False, approve=[enhancement_digest])
        assert applied.success is False
        assert applied.refused == [applied.plan[0].digest]
        assert not (repo / "TEST.md").exists()

    def test_platform_approver_presence_does_not_bypass_change_set_digest_check(self, repo: Path) -> None:
        """Having a platform approver configured must not treat arbitrary change_set items as approved."""
        from types import SimpleNamespace

        from darnit.remediation.plan import PlanItem

        item = PlanItem(
            control_id="C-1",
            step="branch_protection[0]",
            change_sets=[{"digest": "sha256:expected", "operations": [{"op": "enforce_admins"}]}],
            previewable=True,
        )
        executor = _executor(repo, platform=SimpleNamespace(approver=object()))
        assert executor._item_is_approved(item, approvals=["sha256:other"]) is False
        assert executor._item_is_approved(item, approvals=["sha256:expected"]) is True
        assert executor._item_is_approved(item, approvals=[item.digest]) is True


@pytest.mark.unit
class TestDeleteChanges:
    def test_delete_refuses_a_page_whose_digest_changed_after_planning(self, repo: Path, data_root: Path) -> None:
        from darnit.remediation.plan import content_digest

        page = repo / "findings" / "old.md"
        page.parent.mkdir()
        page.write_text("before\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "initial page")
        planned = FileChange(path="findings/old.md", action="delete", before_digest=content_digest("before\n"))
        page.write_text("changed after plan\n", encoding="utf-8")
        _git(repo, "add", "findings/old.md")
        _git(repo, "commit", "-q", "-m", "change page after plan")

        applied = _executor(repo)._write(planned)

        assert (applied.action, applied.reason) == ("none", "digest_mismatch")
        assert page.read_text(encoding="utf-8") == "changed after plan\n"
        assert not data_root.exists()

    def test_delete_refuses_a_symbolic_link(self, repo: Path, data_root: Path) -> None:
        target = repo / "target.md"
        target.write_text("target\n", encoding="utf-8")
        page = repo / "findings" / "old.md"
        page.parent.mkdir()
        page.symlink_to(target)
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "initial symlink")
        planned = FileChange(path="findings/old.md", action="delete", before_digest="sha256:" + "0" * 64)

        applied = _executor(repo)._write(planned)

        assert (applied.action, applied.reason) == ("none", "symbolic_link")
        assert page.is_symlink()
        assert target.read_text(encoding="utf-8") == "target\n"
        assert not data_root.exists()
