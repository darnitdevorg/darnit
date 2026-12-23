# SPDX-License-Identifier: Apache-2.0
"""Minimal new-installation helper used by GT-01.01's exec remediation."""

import argparse
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from darnit.config.context_resolve import resolve_context
from darnit.config.context_storage import framework_definitions
from darnit.config.merger import load_framework_by_name
from darnit.core.error_class import ErrorClass
from darnit.core.executables import find_executable, program_argv
from darnit.trust.decision import target_from_owner_repo

ROOT_KEY = "gittuf_root_key"
POLICY = "refs/gittuf/policy"
RSL = "refs/gittuf/reference-state-log"
FETCH_COMMAND = "git fetch origin 'refs/gittuf/*:refs/gittuf/*'"
REMOTE_TIMEOUT = 20
# ext:: and other remote helpers stay off whatever any configuration allows.
ALLOWED_PROTOCOLS = "file:git:http:https:ssh"
REPOSITORY_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)
AUTH_SIGNS = (
    "authentication failed",
    "could not read username",
    "could not read password",
    "terminal prompts disabled",
    "permission denied",
    "returned error: 401",
    "returned error: 403",
)


class SetupError(RuntimeError):
    """A prerequisite or initialization command failed."""


@dataclass(frozen=True)
class RemoteRefs:
    """What origin holds under refs/gittuf/.

    ``state`` is ``found`` (``refs`` names them), ``none``, ``no_origin``, or
    ``failed`` (``error_class`` and ``error`` say why). ``url`` is origin's
    URL without any http(s) credentials.
    """

    state: Literal["found", "none", "no_origin", "failed"]
    url: str = ""
    refs: dict[str, str] = field(default_factory=dict)
    error_class: ErrorClass | None = None
    error: str = ""


def _redact(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme in ("http", "https") and "@" in parts.netloc:
        return urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))
    return url


def _absolute(repo: str, url: str) -> str:
    """A relative path remote, resolved against the repository, since ls-remote runs elsewhere."""
    head, colon, _ = url.partition(":")
    if "://" in url or os.path.isabs(url) or (colon and "/" not in head):
        return url  # a URL, an absolute path, scp-like host:path, or <transport>::address
    return str((Path(repo) / url).resolve())


def remote_gittuf_refs(repo: str) -> RemoteRefs:
    """List origin's refs/gittuf/* (#1316); a plain ``git clone`` does not fetch them.

    Only reading origin's URL happens in ``repo``. ``ls-remote`` runs in an
    empty directory, so none of the audited repository's configuration
    (``core.sshCommand``, credential helpers, ``url.*.insteadOf``) applies to
    it (#617), and ``GIT_ALLOW_PROTOCOL`` limits it to plain transports.
    """
    try:
        got = subprocess.run(
            program_argv(["git", "remote", "get-url", "origin"], repo),
            cwd=repo,
            input="",
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError as exc:  # includes ExecutableNotFoundError
        return RemoteRefs("failed", error_class="missing_tool", error=str(exc))
    except subprocess.TimeoutExpired:
        return RemoteRefs("failed", error_class="timeout", error="git remote get-url timed out")
    if got.returncode == 2:  # git's exit code for a remote that does not exist
        return RemoteRefs("no_origin")
    if got.returncode:
        return RemoteRefs(
            "failed", error_class="unexpected_exit", error=got.stderr.strip()[:1000] or f"exit {got.returncode}"
        )
    url = _absolute(repo, got.stdout.strip())
    shown = _redact(url)
    env = {name: value for name, value in os.environ.items() if name not in REPOSITORY_ENV}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL=ALLOWED_PROTOCOLS)
    with tempfile.TemporaryDirectory() as empty:
        empty = os.path.realpath(empty)
        env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(empty)
        try:
            # The empty directory is also the working directory git searches
            # for the programs it starts itself (ssh, remote helpers).
            result = subprocess.run(
                program_argv(["git", "ls-remote", "--refs", url, "refs/gittuf/*"], repo, path=env.get("PATH")),
                cwd=empty,
                env=env,
                input="",
                capture_output=True,
                text=True,
                timeout=REMOTE_TIMEOUT,
                start_new_session=os.name == "posix",  # no controlling terminal for prompts
            )
        except FileNotFoundError as exc:
            return RemoteRefs("failed", shown, error_class="missing_tool", error=str(exc))
        except subprocess.TimeoutExpired:
            return RemoteRefs(
                "failed", shown, error_class="timeout", error=f"git ls-remote timed out after {REMOTE_TIMEOUT} seconds"
            )
    if result.returncode:
        error = result.stderr.strip().replace(url, shown)[:1000] or f"exit {result.returncode}"
        error_class: ErrorClass = "auth" if any(sign in error.lower() for sign in AUTH_SIGNS) else "network"
        return RemoteRefs("failed", shown, error_class=error_class, error=error)
    refs = {}
    for line in result.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name.startswith("refs/gittuf/"):
            refs[name] = sha
    return RemoteRefs("found" if refs else "none", shown, refs)


def run(repo: str, *args: str, env: dict[str, str] | None = None) -> str:
    search = (env if env is not None else os.environ).get("PATH")
    result = subprocess.run(
        program_argv(args, repo, path=search), cwd=repo, env=env, input="", capture_output=True, text=True, timeout=60
    )
    if result.returncode:
        raise SetupError(f"{args[0]} {args[1]} failed: {result.stderr.strip()[:1000] or result.returncode}")
    return result.stdout.strip()


def references(repo: str) -> dict[str, str]:
    return dict(
        line.split(" ", 1)
        for line in run(repo, "git", "for-each-ref", "--format=%(refname) %(objectname)", "refs/gittuf/").splitlines()
    )


def initialize(repo: str, owner: str | None = None, name: str | None = None) -> None:
    for tool in ("git", "gittuf", "ssh-keygen"):
        if not find_executable(tool, repo):
            raise SetupError(f"{tool} is not installed or not on PATH")
    if references(repo):
        raise SetupError("refs/gittuf/* already exist; existing metadata has been preserved")
    remote = remote_gittuf_refs(repo)
    if remote.state == "found":
        raise SetupError(
            f"origin already has {', '.join(remote.refs)}; fetch them with {FETCH_COMMAND} instead of creating a new root"
        )
    if remote.state == "failed":
        raise SetupError(
            f"could not check origin for refs/gittuf/* ({remote.error}); "
            "a new root is created only when origin is known to have none"
        )
    definitions = framework_definitions(load_framework_by_name("gittuf"))
    context = resolve_context(
        repo, definitions, target=target_from_owner_repo(owner, name), owner=owner, repo=name, detect=False
    ).usable()
    if not context.get(ROOT_KEY):
        raise SetupError("Ask the maintainer for gittuf_root_key and record it with confirm_project_data first")
    key = Path(context[ROOT_KEY]).expanduser()
    if not key.is_absolute() or not key.is_file() or key.suffix == ".pub":
        raise SetupError("gittuf_root_key must be an absolute path to an existing SSH signing key, not a .pub file")
    # A fingerprint check cannot tell whether the key can actually sign.
    # Sign an empty probe on stdin, in a separate namespace; discard the signature.
    try:
        subprocess.run(
            program_argv(["ssh-keygen", "-Y", "sign", "-n", "darnit-key-check", "-f", str(key)], repo),
            cwd=repo,
            input=b"",
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env={**os.environ, "SSH_ASKPASS_REQUIRE": "never"},
            start_new_session=os.name == "posix",  # no controlling terminal for passphrase prompts
            timeout=5,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise SetupError(
            "The SSH key cannot sign non-interactively. If it has a passphrase, "
            "unlock it in ssh-agent and make that agent available to Darnit before retrying"
        ) from exc
    run(repo, "git", "var", "GIT_AUTHOR_IDENT")
    run(repo, "git", "var", "GIT_COMMITTER_IDENT")

    # Use the chosen identity for metadata signing without editing Git config.
    env = os.environ.copy()
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    for offset, (name, value) in enumerate((("gpg.format", "ssh"), ("user.signingkey", str(key)))):
        env[f"GIT_CONFIG_KEY_{count + offset}"] = name
        env[f"GIT_CONFIG_VALUE_{count + offset}"] = value
    env["GIT_CONFIG_COUNT"] = str(count + 2)
    for command in (
        ("trust", "init", "-k", str(key)),
        ("trust", "stage", "--local-only"),
        ("trust", "apply", "--local-only"),
    ):
        run(repo, "gittuf", *command, env=env)
    if not {POLICY, RSL} <= references(repo).keys():
        raise SetupError("Initialization did not create the applied root and reference state log")


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize gittuf using the maintainer's confirmed SSH key")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--owner", default="")
    parser.add_argument("--name", default="")
    args = parser.parse_args()
    try:
        initialize(args.repo, args.owner or None, args.name or None)
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Initialization stopped: {exc}. Inspect any existing metadata before retrying.", file=sys.stderr)
        return 1
    print("Initial gittuf root applied locally. Branch policy remains a maintainer decision.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
