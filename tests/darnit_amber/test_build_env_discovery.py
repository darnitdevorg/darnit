"""Bounded container build-file discovery for issue #536."""

from pathlib import Path

import pytest
from darnit_amber.handlers import repro_build_env_declared_handler

from darnit.sieve.handler_registry import HandlerResultStatus

from .conftest import repro_ctx

PINNED = f"FROM alpine@sha256:{'a' * 64}\n"


def write_file(root: Path, name: str, content: str) -> None:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("name", ["Dockerfile", "docker/Dockerfile", "docker/prod/Dockerfile.release", "env/Containerfile.dev"])
def test_pinned_container_at_each_depth(tmp_path: Path, name: str) -> None:
    write_file(tmp_path, name, PINNED)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.PASS
    assert result.evidence["containers_inspected"] == [name]


@pytest.mark.parametrize("loose", ["Dockerfile", "docker/Dockerfile.prod"])
def test_any_floating_container_prevents_pass(tmp_path: Path, loose: str) -> None:
    pinned = "docker/Dockerfile.prod" if loose == "Dockerfile" else "Dockerfile"
    write_file(tmp_path, pinned, PINNED)
    write_file(tmp_path, loose, "FROM alpine:latest\n")
    write_file(tmp_path, "Vagrantfile", "config.vm.box = 'ubuntu/jammy64'\n")
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert result.evidence["unpinned_images"] == [f"{loose}: alpine:latest"]


def test_arg_tag_with_literal_digest_passes(tmp_path: Path) -> None:
    write_file(tmp_path, "Dockerfile", f"ARG PY=3.12\nFROM python:${{PY}}-slim@sha256:{'a' * 64}\n")
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.PASS
    assert "unpinned_images" not in result.evidence


def test_all_containers_are_inspected(tmp_path: Path) -> None:
    write_file(tmp_path, "Dockerfile", PINNED)
    write_file(tmp_path, "docker/Containerfile", PINNED)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.PASS
    assert set(result.evidence["containers_inspected"]) == {"Dockerfile", "docker/Containerfile"}


def test_unreadable_container_prevents_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from darnit_amber import handlers

    write_file(tmp_path, "Dockerfile", PINNED)
    write_file(tmp_path, "docker/Dockerfile", PINNED)
    read = handlers.read_repository_text

    def read_with_failure(root: Path, target: Path) -> str:
        if target.parent.name == "docker":
            raise PermissionError("access denied")
        return read(root, target)

    monkeypatch.setattr(handlers, "read_repository_text", read_with_failure)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert result.evidence["containers_unreadable"] == ["docker/Dockerfile"]


def test_unreadable_directory_prevents_deferred_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_file(tmp_path, "docker/Dockerfile", PINNED)
    write_file(tmp_path, "Vagrantfile", "config.vm.box = 'ubuntu/jammy64'\n")
    iterdir = Path.iterdir

    def fail_search(path: Path):
        if path == tmp_path / "docker":
            raise PermissionError("access denied")
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", fail_search)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert "Could not search" in result.message


@pytest.mark.parametrize("directory", ["a/b/c", ".hidden", "vendor", "node_modules", "docs", "examples", "app/docs"])
def test_excluded_directories_are_not_searched(tmp_path: Path, directory: str) -> None:
    write_file(tmp_path, f"{directory}/Dockerfile", PINNED)
    assert repro_build_env_declared_handler({}, repro_ctx(tmp_path)).status == HandlerResultStatus.INCONCLUSIVE


def test_symlinked_directory_is_not_searched(tmp_path: Path) -> None:
    write_file(tmp_path, "outside/Dockerfile", PINNED)
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        (repo / "linked").symlink_to(tmp_path / "outside", target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("creating symlinks requires Windows developer mode or elevated privileges")
    assert repro_build_env_declared_handler({}, repro_ctx(repo)).status == HandlerResultStatus.INCONCLUSIVE


def test_compose_alone_does_not_pass(tmp_path: Path) -> None:
    write_file(tmp_path, "docker/docker-compose.yml", "services:\n  app:\n    image: alpine:latest\n")
    assert repro_build_env_declared_handler({}, repro_ctx(tmp_path)).status == HandlerResultStatus.INCONCLUSIVE


def test_root_strong_declaration_keeps_precedence(tmp_path: Path) -> None:
    write_file(tmp_path, "flake.nix", "{}")
    write_file(tmp_path, "docker/Dockerfile", "FROM alpine:latest\n")
    assert repro_build_env_declared_handler({}, repro_ctx(tmp_path)).status == HandlerResultStatus.PASS


def test_documented_container_in_readme_unpinned_warns(tmp_path: Path) -> None:
    readme_content = (
        "# AEADProtocols Artifact\n\n"
        "To reproduce our findings in an isolated environment:\n"
        "```bash\n"
        "$ docker pull aeads/tamarin\n"
        "$ docker run -it -v $PWD:/opt/case-studies aeads/tamarin bash\n"
        "```\n"
    )
    write_file(tmp_path, "README.md", readme_content)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert "Build environment" not in result.message
    assert "README.md mentions container images (docker pull aeads/tamarin)" in result.message
    assert "if one of them is the build environment, pin it by digest" in result.message
    assert result.evidence["env_files_found"] == []
    assert "containers_inspected" not in result.evidence
    assert result.evidence["unpinned_images"] == ["README.md: aeads/tamarin"]
    assert len(result.evidence["documented_containers"]) == 1
    assert result.evidence["documented_containers"][0]["image"] == "aeads/tamarin"


def test_documented_container_in_readme_digest_pinned_passes(tmp_path: Path) -> None:
    digest = "sha256:" + "a" * 64
    readme_content = (
        "# Reproducible Container\n\n"
        "```sh\n"
        f"docker pull aeads/tamarin@{digest}\n"
        f"docker run -it -v $PWD:/work aeads/tamarin@{digest} bash\n"
        "```\n"
    )
    write_file(tmp_path, "README.md", readme_content)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.PASS
    assert "Build environment declared" not in result.message
    assert (
        f"README.md mentions container images pinned by digest (docker pull aeads/tamarin@{digest})" in result.message
    )
    assert result.evidence["env_files_found"] == []
    assert "containers_inspected" not in result.evidence
    assert result.evidence["documented_containers"][0]["classification"] == "digest"


def test_unrelated_test_database_docker_run_reported_as_candidate(tmp_path: Path) -> None:
    digest = "sha256:" + "b" * 64

    unpinned_repo = tmp_path / "unpinned"
    write_file(
        unpinned_repo,
        "README.md",
        "Start a database for the tests: `docker run -d -p 5432:5432 postgres:16`\n",
    )
    unpinned_res = repro_build_env_declared_handler({}, repro_ctx(unpinned_repo))
    assert unpinned_res.status == HandlerResultStatus.INCONCLUSIVE
    assert "Build environment" not in unpinned_res.message
    assert "README.md mentions container images (docker run -d -p 5432:5432 postgres:16)" in unpinned_res.message
    assert "if one of them is the build environment, pin it by digest" in unpinned_res.message
    assert unpinned_res.evidence["env_files_found"] == []
    assert unpinned_res.evidence["unpinned_images"] == ["README.md: postgres:16"]
    assert unpinned_res.evidence["documented_containers"] == [
        {
            "file": "README.md",
            "command": "docker run -d -p 5432:5432 postgres:16",
            "image": "postgres:16",
            "classification": "tag",
        }
    ]

    pinned_repo = tmp_path / "pinned"
    write_file(
        pinned_repo,
        "README.md",
        f"Start a database for the tests: `docker run -d -p 5432:5432 postgres@{digest}`\n",
    )
    pinned_res = repro_build_env_declared_handler({}, repro_ctx(pinned_repo))
    assert pinned_res.status == HandlerResultStatus.PASS
    assert "Build environment declared" not in pinned_res.message
    assert "confirm whether one of them is the build environment" in pinned_res.message
    assert pinned_res.evidence["env_files_found"] == []
    assert "containers_inspected" not in pinned_res.evidence
    assert pinned_res.evidence["documented_containers"] == [
        {
            "file": "README.md",
            "command": f"docker run -d -p 5432:5432 postgres@{digest}",
            "image": f"postgres@{digest}",
            "classification": "digest",
        }
    ]


def test_documented_container_via_docker_run_only(tmp_path: Path) -> None:
    readme_content = "Run `docker run -it -v $PWD:/opt/case-studies aeads/tamarin bash` to start."
    write_file(tmp_path, "README.md", readme_content)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert "docker run -it -v $PWD:/opt/case-studies aeads/tamarin bash" in result.message
    assert result.evidence["env_files_found"] == []
    assert result.evidence["unpinned_images"] == ["README.md: aeads/tamarin"]


def test_documented_container_podman_supported(tmp_path: Path) -> None:
    readme_content = "$ podman pull quay.io/example/analysis:v1.0\n"
    write_file(tmp_path, "README.md", readme_content)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert "quay.io/example/analysis:v1.0" in result.message
    assert result.evidence["env_files_found"] == []


def test_physical_container_file_takes_precedence_over_readme(tmp_path: Path) -> None:
    write_file(tmp_path, "Dockerfile", PINNED)
    write_file(tmp_path, "README.md", "$ docker pull unpinned/tool:latest\n")
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.PASS
    assert result.evidence["containers_inspected"] == ["Dockerfile"]
    assert "documented_containers" not in result.evidence


def test_no_build_env_records_searched_evidence(tmp_path: Path) -> None:
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert result.message == "No build environment declaration found"
    assert "README*" in result.evidence["searched"]
    assert "Dockerfile" in result.evidence["searched"]
    assert "flake.nix" in result.evidence["searched"]


def test_extract_documented_containers_filters_headings_placeholders_and_prose() -> None:
    from darnit_amber.container_pinning import extract_documented_containers

    text = (
        "# Docker Pull Tutorial\n"
        "## docker run guide\n"
        "`docker pull` selects the right architecture automatically.\n"
        "Use docker pull to download images.\n"
        "Run `docker run <image-name>` or `docker pull ghcr.io/org/app:v<X.Y.Z>` or `docker pull [image]`.\n"
        "Start a database for the tests: `docker run -d -p 5432:5432 postgres:16`\n"
        "To execute tests:\n"
        "$ docker pull --platform linux/amd64 myorg/test-runner:1.2\n"
    )
    extracted = extract_documented_containers(text)
    assert extracted == [
        ("docker run -d -p 5432:5432 postgres:16", "postgres:16"),
        ("docker pull --platform linux/amd64 myorg/test-runner:1.2", "myorg/test-runner:1.2"),
    ]


def test_documented_container_does_not_conclude_control_pass_under_fail_ceiling(tmp_path: Path) -> None:
    from darnit_amber.implementation import AmberImplementation

    from darnit.config import load_controls_from_framework, load_framework_config
    from darnit.sieve.models import CheckContext
    from darnit.sieve.orchestrator import SieveOrchestrator

    impl = AmberImplementation()
    impl.register_handlers()
    controls = {
        c.control_id: c for c in load_controls_from_framework(load_framework_config(impl.get_framework_config_path()))
    }
    re_01_02 = controls["RE-01.02"]

    digest = "sha256:" + "c" * 64
    write_file(
        tmp_path,
        "README.md",
        f"Start a database for the tests: `docker run -d -p 5432:5432 postgres@{digest}`\n",
    )
    ctx = CheckContext(
        owner="org",
        repo="repo",
        local_path=str(tmp_path),
        default_branch="main",
        control_id="RE-01.02",
    )
    sieve_result = SieveOrchestrator(stop_on_llm=True).verify(re_01_02, ctx)
    assert sieve_result.status == "WARN"
    assert sieve_result.evidence["env_files_found"] == []
    assert "documented_containers" in sieve_result.evidence
    assert "Build environment" not in sieve_result.message
    assert "confirm whether one of them is the build environment" in sieve_result.message
    assert sieve_result.message.endswith("(evidence only)")


def test_documented_docker_run_split_over_lines_is_found(tmp_path: Path) -> None:
    readme = "```bash\ndocker run --rm \\\n  -v $PWD:/work \\\n  python:3.12 make\n```\n"
    write_file(tmp_path, "README.md", readme)
    result = repro_build_env_declared_handler({}, repro_ctx(tmp_path))
    assert result.status == HandlerResultStatus.INCONCLUSIVE
    assert result.evidence["unpinned_images"] == ["README.md: python:3.12"]
    assert result.evidence["documented_containers"][0]["command"] == "docker run --rm -v $PWD:/work python:3.12 make"


@pytest.mark.parametrize(
    ("text", "images"),
    [
        ("```\ndocker pull \\\n```\nalpine:latest is small\n", []),
        ("```\n# old way \\\ndocker pull alpine:3.20\n```\n", ["alpine:3.20"]),
        ("```\ndocker pull \\\n  alpine:3.20", ["alpine:3.20"]),
    ],
    ids=["fence ends the command", "comment is not continued", "no newline at end of file"],
)
def test_continued_command_boundaries(text: str, images: list[str]) -> None:
    from darnit_amber.container_pinning import extract_documented_containers

    assert [image for _, image in extract_documented_containers(text)] == images
