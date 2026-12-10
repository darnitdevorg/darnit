"""ExecutionRequest validation and ExecutionPlan digest binding (#824; framework-design 16.1)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from darnit.execution import PROFILE, ContainerTarget, ExecutionPlan, HostTarget
from darnit.remediation.plan import digest
from tests.darnit.execution.conftest import IMAGE, REPOSITORY, container_request, host_request

COMMIT = "1" * 40
OTHER_COMMIT = "2" * 40


def plan_of(request, *, commit: str = COMMIT, repository: str = REPOSITORY) -> ExecutionPlan:
    return ExecutionPlan(repository=repository, commit=commit, request=request)


@pytest.mark.unit
class TestRequest:
    @pytest.mark.parametrize(
        "image",
        [
            "registry.example/lab/experiment:latest",
            "registry.example/lab/experiment",
            "registry.example/lab/experiment:v1@sha256:" + "a" * 64,
            "registry.example/lab/experiment@sha256:" + "A" * 64,
            "registry.example/lab/experiment@sha256:" + "a" * 63,
            "registry.example/lab/experiment@sha512:" + "a" * 128,
        ],
    )
    def test_an_image_must_be_named_by_digest_alone(self, image: str) -> None:
        with pytest.raises(ValidationError, match="image"):
            ContainerTarget(image=image)

    def test_a_registry_port_is_not_a_tag(self) -> None:
        image = "localhost:5000/lab/experiment@sha256:" + "b" * 64

        assert ContainerTarget(image=image).image == image

    def test_network_defaults_to_none(self) -> None:
        assert ContainerTarget(image=IMAGE).network == "none"

    @pytest.mark.parametrize("argv", [[], [""], ["sh", "a\x00b"]])
    def test_argv_must_name_a_program_without_nul(self, argv: list[str]) -> None:
        with pytest.raises(ValidationError):
            host_request(argv=argv)

    @pytest.mark.parametrize("workdir", ["../x", "/abs", ".git", ".git/hooks", "a/../../x", "a\\b", ""])
    def test_workdir_stays_inside_the_commit(self, workdir: str) -> None:
        with pytest.raises(ValidationError):
            host_request(workdir=workdir)

    def test_workdir_is_normalized(self) -> None:
        assert host_request(workdir="src/./lib").workdir == "src/lib"
        assert host_request().workdir == "."

    @pytest.mark.parametrize("env", [{"1BAD": "x"}, {"A-B": "x"}, {"OK": "a\x00b"}, {"": "x"}])
    def test_env_names_and_values_are_checked(self, env: dict[str, str]) -> None:
        with pytest.raises(ValidationError):
            host_request(env=env)

    @pytest.mark.parametrize("timeout_s", [0, -1, 24 * 60 * 60 + 1, True, "60"])
    def test_timeout_is_bounded_and_strict(self, timeout_s) -> None:
        with pytest.raises(ValidationError):
            host_request(timeout_s=timeout_s)

    @pytest.mark.parametrize("commit", ["HEAD", "main", "1" * 39, "A" * 40, "1" * 41])
    def test_commit_is_a_full_object_id(self, commit: str) -> None:
        with pytest.raises(ValidationError):
            host_request(commit=commit)

    def test_unknown_fields_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            host_request(mounts=["/var/run/docker.sock:/var/run/docker.sock"])
        with pytest.raises(ValidationError):
            ContainerTarget(image=IMAGE, privileged=True)

    @pytest.mark.parametrize(
        "build",
        [
            lambda: host_request(env={"SEED\n": "7"}),
            lambda: host_request(commit=COMMIT + "\n"),
            lambda: ContainerTarget(image=IMAGE + "\n"),
            lambda: plan_of(host_request(), commit=COMMIT + "\n"),
        ],
        ids=["env-name", "request-commit", "image", "plan-commit"],
    )
    def test_a_trailing_newline_does_not_pass_a_pattern(self, build) -> None:
        """``re.match`` with ``$`` accepts one trailing newline; each pattern must match the whole value (R2-2)."""
        with pytest.raises(ValidationError):
            build()


@pytest.mark.unit
class TestPlanDigest:
    def test_digest_is_the_043_digest_of_the_plan(self) -> None:
        plan = plan_of(host_request())

        assert plan.profile == PROFILE
        assert plan.digest == digest(plan.model_dump(mode="json", exclude={"digest"}))
        assert plan.digest.startswith("sha256:")

    def test_digest_is_stable(self) -> None:
        assert plan_of(host_request()).digest == plan_of(host_request()).digest

    @pytest.mark.parametrize(
        "change",
        [
            {"argv": ["sh", "other.sh"]},
            {"argv": ["sh", "run.sh", ""]},
            {"workdir": "src"},
            {"env": {"SEED": "1"}},
            {"timeout_s": 60},
            {"requested_by": "fake-plugin:other"},
            {"target": ContainerTarget(image=IMAGE)},
        ],
    )
    def test_every_request_field_is_bound(self, change: dict) -> None:
        assert plan_of(host_request(**change)).digest != plan_of(host_request()).digest

    def test_container_image_and_network_are_bound(self) -> None:
        base = plan_of(container_request()).digest
        other_image = container_request(target=ContainerTarget(image=IMAGE.replace("a" * 64, "c" * 64)))

        assert plan_of(other_image).digest != base
        assert plan_of(container_request(network="default")).digest != base

    def test_host_and_container_never_share_a_digest(self) -> None:
        assert plan_of(host_request()).digest != plan_of(host_request(target=ContainerTarget(image=IMAGE))).digest

    def test_commit_and_repository_are_bound(self) -> None:
        base = plan_of(host_request()).digest

        assert plan_of(host_request(), commit=OTHER_COMMIT).digest != base
        assert plan_of(host_request(), repository="github.com/example-org/other").digest != base

    def test_a_digest_that_does_not_match_is_refused(self) -> None:
        plan = plan_of(host_request())

        with pytest.raises(ValidationError, match="digest does not match"):
            ExecutionPlan(repository=REPOSITORY, commit=OTHER_COMMIT, request=host_request(), digest=plan.digest)

    def test_the_requested_commit_must_be_the_planned_commit(self) -> None:
        with pytest.raises(ValidationError, match="commit"):
            plan_of(host_request(commit=OTHER_COMMIT))

    @pytest.mark.parametrize("repository", ["example", "../../etc", "github.com/../x"])
    def test_repository_is_a_canonical_identity(self, repository: str) -> None:
        with pytest.raises(ValidationError):
            plan_of(host_request(), repository=repository)

    def test_kind_follows_the_target(self) -> None:
        assert plan_of(host_request()).kind == "host"
        assert plan_of(host_request(target=HostTarget())).kind == "host"
        assert plan_of(container_request()).kind == "container"
