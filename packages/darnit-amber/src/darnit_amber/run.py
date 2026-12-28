"""
`darnit-amber run`: run an experiment under Witness and store a signed record of it (darnit #677).

The experiment is not changed: amber clones its source, runs the command there, and writes everything it
records into a bundle (utils.py; default `<source>/.amber/`). A run is `<bundle>/runs/<id>/`:

  amber.sigstore.json  amber's statement (predicate PREDICATE_TYPE): the command, its exit code, the digests
                       of its results, the environment lock, and the digest of Witness's statement. Signed
                       keyless by default: a Sigstore bundle for the researcher's identity (utils.py).
  amber.intoto.json    the same statement, instead, when signed with a key (`--key`): a DSSE envelope
  witness.intoto.json  Witness's attestation collection: git, materials, products, the command's stdout
                       and, when traced, every file each process opened. Witness signs it with the key, or
                       keyless with a key made for this run alone; either way the statement binds it by digest.
  outputs/<path>       copies of the results (the files named with `--results`), so they travel with the run

The run's id is the sha256 of amber's statement.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from darnit.core.executables import find_executable, program_argv

from .environment import build_lock, docker_run
from .utils import (
    AMBER_FILE,
    DEFAULT_BUNDLE,
    ENV_ALLOWLIST,
    EXIT_MARKER,
    PAYLOAD_TYPE,
    PREDICATE_TYPE,
    PUBLIC_KEY_FILE,
    SIGSTORE_FILE,
    TSA_URL,
    WITNESS_FILE,
    RunError,
    call,
    canonical,
    contained_path,
    exit_code,
    experiment_argv,
    identity_token,
    key_fingerprint,
    output_path,
    public_key_pem,
    run_dir,
    sha256,
    sign_keyless,
    witness_attestations,
)

# The default bundle lives inside the source, so the clean-checkout check ignores it (it is never committed).
EXCLUDE_BUNDLE = f":(exclude){DEFAULT_BUNDLE}"

# The subject name of a run of a checkout or local archive with no remote. The subject's digest (the commit
# or archive sha256) identifies it; the path or filename would only say where the researcher keeps it.
LOCAL_SUBJECT = "local"

ARCHIVE_EXTENSIONS = (
    ".zip",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz2",
    ".tar.xz",
    ".txz",
    ".tar",
)


def _is_url(source: str) -> bool:
    return source.lower().startswith(("https://", "http://", "ssh://")) or source.startswith("git@")


def _sanitize_url(url: str) -> str:
    """Strip credentials, query string, and fragment from a URL before recording or displaying it."""
    if not url.lower().startswith(("https://", "http://", "ssh://")):
        return url
    parsed = urlsplit(url)
    user = f"{parsed.username}@" if parsed.scheme == "ssh" and parsed.username else ""
    host = user + (parsed.hostname or "") + (f":{parsed.port}" if parsed.port else "")
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


def _is_archive(source: str | Path) -> bool:
    s = str(source)
    if not isinstance(source, Path) and _is_url(s):
        name = urlsplit(s).path.lower()
    else:
        name = Path(s).name.lower()
    return name.endswith(ARCHIVE_EXTENSIONS)


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects that downgrade or leave ``https://`` during archive downloads."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme.lower() != "https":
            raise RunError(f"archive URLs must use https:// (refusing redirect to {_sanitize_url(newurl)})")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_url(url: str, dest: Path) -> str:
    """Download an HTTPS archive ``url`` to ``dest`` and return its sha256 digest."""
    if urlsplit(url).scheme.lower() != "https":
        raise RunError(f"archive URLs must use https:// (got {_sanitize_url(url)})")
    req = urllib.request.Request(url, headers={"User-Agent": "darnit-amber"})
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler, urllib.request.HTTPSHandler)
    h = hashlib.sha256()
    try:
        with opener.open(req, timeout=120) as resp:
            final_url = resp.geturl()
            if final_url and urlsplit(final_url).scheme.lower() != "https":
                raise RunError(f"archive URLs must use https:// (got {_sanitize_url(final_url)})")
            with open(dest, "wb") as f:
                while chunk := resp.read(65536):
                    f.write(chunk)
                    h.update(chunk)
    except RunError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RunError(f"downloading {_sanitize_url(url)} failed: {e}") from e
    return h.hexdigest()


def _validate_archive_member_path(name: str, dest: Path) -> Path:
    """Validate an archive member path resolves inside ``dest`` (blocks traversal, absolute, and drive paths)."""
    normalized = name.replace("\\", "/")
    if not normalized or normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise RunError(f"archive contains path traversing outside destination: {name}")
    target = (dest / Path(*normalized.split("/"))).resolve()
    if not target.is_relative_to(dest):
        raise RunError(f"archive contains path traversing outside destination: {name}")
    return target


def _validate_tar_member(member: tarfile.TarInfo, dest: Path) -> None:
    """Fallback archive safety check for Python <3.12 (mirrors tarfile data_filter containment rules)."""
    if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
        raise RunError(f"archive contains unsupported special file: {member.name}")
    target = _validate_archive_member_path(member.name, dest)
    if member.issym() or member.islnk():
        link = member.linkname.replace("\\", "/")
        if not link or link.startswith("/") or (len(link) >= 2 and link[1] == ":"):
            raise RunError(f"archive contains link escaping destination: {member.name} -> {member.linkname}")
        base = dest if member.islnk() else target.parent
        resolved_link = (base / Path(*link.split("/"))).resolve()
        if not resolved_link.is_relative_to(dest):
            raise RunError(f"archive contains link escaping destination: {member.name} -> {member.linkname}")


def _unpack_archive(archive_path: Path, dest: Path) -> None:
    """Safely unpack a zip or tar archive into ``dest``, blocking path traversal and escaping links."""
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    name = archive_path.name.lower()
    if name.endswith(".zip"):
        try:
            with zipfile.ZipFile(archive_path) as zf:
                extracted_modes: list[tuple[Path, int]] = []
                for member in zf.infolist():
                    target = _validate_archive_member_path(member.filename, dest)
                    unix_mode = member.external_attr >> 16
                    if stat.S_ISLNK(unix_mode):
                        raise RunError(f"archive contains unsupported symlink entry: {member.filename}")
                    if not member.is_dir() and (unix_mode & 0o755):
                        extracted_modes.append((target, unix_mode & 0o755))
                zf.extractall(dest)
                for target, mode in extracted_modes:
                    if target.is_file():
                        target.chmod(mode)
        except RunError:
            raise
        except (zipfile.BadZipFile, OSError, ValueError) as e:
            raise RunError(f"failed to unpack {archive_path.name}: {e}") from e
    elif name.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar")):
        try:
            with tarfile.open(archive_path) as tf:
                if hasattr(tarfile, "data_filter"):
                    try:
                        tf.extractall(dest, filter="data")
                    except tarfile.FilterError as e:
                        raise RunError(f"archive contains path traversing outside destination: {e}") from e
                else:
                    for member in tf.getmembers():
                        _validate_tar_member(member, dest)
                    tf.extractall(dest)
        except RunError:
            raise
        except (tarfile.TarError, EOFError, OSError, ValueError) as e:
            raise RunError(f"failed to unpack {archive_path.name}: {e}") from e
    else:
        raise RunError(f"unsupported archive format: {archive_path.name}")


def _prepare_archive(source: str, expected_sha256: str | None, dest: Path, tmp: Path) -> tuple[str, str]:
    """Fetch/hash an archive artifact, enforce optional expected digest, unpack into ``dest``, return (subject, sha256)."""
    if _is_url(source):
        url_name = Path(urlsplit(source).path).name or "archive.zip"
        archive_file = tmp / f"downloaded-{url_name}"
        actual_sha256 = _download_url(source, archive_file)
        subject = _sanitize_url(source)
    else:
        local = Path(source).resolve()
        if not local.is_file():
            raise RunError(f"{source} is not an archive file")
        archive_file = local
        with open(local, "rb") as f:
            actual_sha256 = hashlib.file_digest(f, "sha256").hexdigest()
        subject = LOCAL_SUBJECT

    if expected_sha256 and actual_sha256 != expected_sha256:
        raise RunError(f"archive digest differs from bundle: expected {expected_sha256}, got {actual_sha256}")

    _unpack_archive(archive_file, dest)
    return subject, actual_sha256


def run(
    source: str,
    key: Path | None,
    command: str,
    bundle: Path,
    *,
    results: list[str] | None = None,
    tsa: str | None = TSA_URL,
    trace: bool | None = None,
    record_failure: bool = False,
) -> dict[str, Any]:
    """
    Run `command` in a fresh clone of `source` under Witness, then sign and store the record in `bundle`.

    key:             the researcher's signing key; None signs keyless, as the identity they sign in with after the run
    record_failure:  record the run even if the command fails (by default a failing run is not recorded)
    """
    with tempfile.TemporaryDirectory(prefix="amber-run-") as tmp:
        observed = observe(source, command, key, Path(tmp) / "checkout", results=results, tsa=tsa, trace=trace)

    # A command that failed is usually a mistake (a wrong path, a missing file), not a result worth signing.
    if observed["exit_code"] != 0 and not record_failure:
        raise RunError("nothing recorded. To record a failing run on purpose, run it again with --record-failure.")
    return record(observed, key, bundle, tsa=tsa)


def observe(
    source: str,
    command: str,
    key: Path | None,
    checkout: Path,
    *,
    commit: str | None = None,
    archive_sha256: str | None = None,
    results: list[str] | None = None,
    tsa: str | None = TSA_URL,
    trace: bool | None = None,
    image: dict[str, Any] | None = None,
    log: Path | None = None,
) -> dict[str, Any]:
    """
    Clone `source` (or unpack archive `source`) into `checkout`, run `command` under Witness, and return what it saw.

    commit:          the commit to run (default: HEAD of a local checkout, which must then be clean)
    archive_sha256:  when set (rerun of an archive bundle), verify the fetched archive matches this digest
    results:         the files, or directories of files, the command writes that are its results: recorded by
                     digest, copied into the run, and compared by a rerun (default: none)
    trace:           record every file the command reads, for the environment lock (default: on Linux,
                     the only place Witness can trace)
    image:           run inside this image (a rerun); Witness then runs here, untraced, around `docker run`
    log:             file that gets every command run and its output
    """

    if not find_executable("witness"):
        raise RunError("witness binary not found on PATH (https://github.com/in-toto/witness)")
    trace = (sys.platform.startswith("linux") if trace is None else trace) and image is None
    checkout = checkout.resolve()

    is_local_dir = not _is_url(source) and Path(source).is_dir()
    is_archive = (archive_sha256 is not None) or (not is_local_dir and _is_archive(source))

    # 1. A fresh checkout or unpacked archive, so the experiment reads only what that artifact holds.
    expected_sha256 = archive_sha256
    actual_sha256: str | None = None
    if is_archive:
        with tempfile.TemporaryDirectory(prefix="amber-fetch-") as fetch_tmp:
            subject, actual_sha256 = _prepare_archive(source, expected_sha256, checkout, Path(fetch_tmp))
        commit = None
    else:
        subject = _clone(source, commit, checkout)
        commit = call(["git", "-C", str(checkout), "rev-parse", "HEAD"]).stdout.strip()
    where = " in the image" if image else (" (traced)" if trace else "")
    ref_label = f"archive {actual_sha256[:12]}" if actual_sha256 else f"commit {commit[:7]}"
    print(f"amber: running `{command}` at {ref_label}{where}", file=sys.stderr)

    # 2. Witness runs the command, shows its output, and signs what it saw: the command and its stdout,
    #    the files it created or changed ("product"), and with --trace every file each process opened.
    started_at = datetime.now(UTC).isoformat()
    runner = docker_run(image, checkout) if image else []
    attestors = "product" if is_archive else "git"
    witness = ["witness", "run", "-l", "error", "--step", "experiment", "--attestations", attestors]
    if trace:
        # Witness also records the environment variables: keep only the allowlisted ones.
        allowed = [arg for name in ENV_ALLOWLIST for arg in ("--env-allow-sensitive-key", name)]
        witness += ["--trace", "--env-filter-sensitive-vars", "--env-add-sensitive-key", "*", *allowed]

    with tempfile.TemporaryDirectory(prefix="amber-witness-") as tmp:
        witness_json = Path(tmp) / "witness.json"
        # Witness signs with the researcher's key, or, signing keyless, with a key made for this run alone.
        witness_key = key.resolve() if key else _throwaway_key(Path(tmp))
        timestamp = ["-t", tsa] if tsa and key else []
        witness += ["-k", str(witness_key), *timestamp, "-o", str(witness_json), "--"]
        argv = [*witness, *experiment_argv(command, runner)]
        returncode, stdout = _show_output(argv, checkout)
        if log is not None:
            with log.open("a") as f:
                f.write(f"$ {shlex.join(argv)}\n[exit {returncode}]\n{stdout}\n")
        if returncode != 0 or not witness_json.exists():
            raise RunError("witness run failed (its output is above)")
        witness_envelope = json.loads(witness_json.read_bytes())

    attestations = witness_attestations(witness_envelope)
    command_run = attestations.get("command-run") or {}
    products = {path: d.get("digest", {}).get("sha256") for path, d in (attestations.get("product") or {}).items()}

    # 3. The exit code, from the last line of the stdout Witness recorded.
    code = exit_code(command_run.get("stdout") or "")
    if code is None:
        raise RunError("Witness's record of the command's output does not end with its exit code")
    print(f"amber: the experiment {'finished' if code == 0 else f'failed (exit {code})'}", file=sys.stderr)

    # 4. The environment lock, now, while this environment exists: resolvers read its package databases.
    lock = None
    if trace and command_run.get("processes"):
        env = {name: os.environ[name] for name in ENV_ALLOWLIST if name in os.environ}
        lock = build_lock(command_run, checkout, exclude=set(products), env=env)

    # 5. The results: the files the command created or changed that `results` names, by digest, and their
    #    bytes, to be copied into the run's directory so they travel with it.
    named = [r.rstrip("/") for r in results or []]
    paths = [path for path in sorted(products) if any(path == r or path.startswith(r + "/") for r in named)]
    output_files = {}
    for path in paths:
        file = contained_path(checkout, path)
        if products[path] and file.is_file() and sha256(file.read_bytes()) == products[path]:
            output_files[path] = file.read_bytes()

    return {
        "subject": subject,
        "commit": commit,
        "archive_sha256": actual_sha256,
        "started_at": started_at,
        "command": command,
        "runner": runner,
        "exit_code": code,
        "outputs": {path: products[path] for path in paths},
        "lock": lock,
        "output_files": output_files,
        "witness_envelope": witness_envelope,
    }


def record(
    observed: dict[str, Any],
    key: Path | None,
    bundle: Path,
    *,
    tsa: str | None = TSA_URL,
    reruns: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Sign a statement over what `observe` saw, and store it with Witness's envelope in `<bundle>/runs/<id>/`.

    key:    the signing key; None signs keyless (the researcher signs in now, after the run)
    reruns: a rerun's comparison with the run it repeats (rerun.py).
    """
    witness_envelope = observed["witness_envelope"]

    # Who signs: the key, or the identity of a Sigstore login (its certificate lasts minutes, so it is asked now).
    if key is None:
        token = identity_token()
        signing = {"method": "sigstore", "identity": token.identity, "issuer": token.federated_issuer}
    else:
        signing = {"method": "key", "key_fingerprint": key_fingerprint(key), "timestamp_authority": tsa}

    digest = (
        {"sha256": observed["archive_sha256"]} if observed.get("archive_sha256") else {"gitCommit": observed["commit"]}
    )
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": observed["subject"], "digest": digest}],
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "started_at": observed["started_at"],
            "command": observed["command"],
            "runner": observed["runner"],
            "exit_code": observed["exit_code"],
            "outputs": observed["outputs"],  # path -> sha256 (None: the run did not produce it)
            "environment": observed["lock"],  # environment.py; None when not traced
            "witness": {"payload_sha256": sha256(base64.b64decode(witness_envelope["payload"]))},
            "signing": signing,
            "claims": None,  # not designed yet: a run records no verdict, a rerun compares outputs
            "reruns": reruns,
        },
    }

    run_id = sha256(canonical(statement))
    directory = run_dir(bundle, run_id)

    # Keyless: a Sigstore bundle, kept as it is (verify checks it with sigstore).
    if key is None:
        _write_run(directory, observed, SIGSTORE_FILE, sign_keyless(canonical(statement), token))
        return {"id": run_id, "statement": statement, "lock": observed["lock"]}

    # With a key: the researcher signs the canonical statement (with Witness, so one tool holds the key).
    with tempfile.TemporaryDirectory(prefix="amber-sign-") as tmp:
        unsigned, signed = Path(tmp) / "statement.json", Path(tmp) / "signed.json"
        unsigned.write_bytes(canonical(statement))
        sign = ["witness", "sign", "-l", "error", "-f", str(unsigned), "-o", str(signed), "-t", PAYLOAD_TYPE]
        sign += ["-k", str(key.resolve()), *(["--timestamp-servers", tsa] if tsa else [])]
        call(sign)
        envelope = json.loads(signed.read_text())
    if base64.b64decode(envelope["payload"]) != canonical(statement):
        raise RunError("witness sign changed the statement")

    # The bundle holds runs signed with one key, and that key's public half.
    public_key = public_key_pem(key)
    key_file = bundle / PUBLIC_KEY_FILE
    if key_file.exists() and key_file.read_bytes() != public_key:
        raise RunError(f"{bundle} holds runs signed with another key; use another --output")
    bundle.mkdir(parents=True, exist_ok=True)
    key_file.write_bytes(public_key)

    _write_run(directory, observed, AMBER_FILE, envelope)
    return {"id": run_id, "statement": statement, "lock": observed["lock"]}


def _write_run(directory: Path, observed: dict[str, Any], name: str, signed: dict[str, Any]) -> None:
    """A run's directory: the copies of its results, Witness's envelope, and last the signed statement."""
    directory.mkdir(parents=True, exist_ok=True)
    for path, data in observed["output_files"].items():
        output_path(directory, path).parent.mkdir(parents=True, exist_ok=True)
        output_path(directory, path).write_bytes(data)
    (directory / WITNESS_FILE).write_text(json.dumps(observed["witness_envelope"], indent=2) + "\n")
    (directory / name).write_text(json.dumps(signed, indent=2) + "\n")  # last: a run without it is incomplete


def _throwaway_key(directory: Path) -> Path:
    """A new ed25519 key in `directory`, for Witness to sign one keyless run with; it is never kept."""
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric import ed25519

    path = directory / "witness-key.pem"
    private = ed25519.Ed25519PrivateKey.generate()
    path.write_bytes(private.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()))
    return path


def _show_output(argv: list[str], cwd: Path) -> tuple[int, str]:
    """
    Run `argv` (Witness around the experiment), showing the experiment's output as it comes; return
    (exit code, stdout). The wrapper's exit-code line, and the blank line before it, are for Witness, not shown.
    """
    stdout, held = [], ""
    print("─── experiment output " + "─" * 30, file=sys.stderr, flush=True)
    with subprocess.Popen(
        program_argv(argv), stdout=subprocess.PIPE, text=True, cwd=cwd, stdin=subprocess.DEVNULL
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            stdout.append(line)
            if line.startswith(EXIT_MARKER):
                held = ""
                continue
            sys.stdout.write(held)
            held = ""
            if line == "\n":
                held = line  # shown only if the exit-code line does not follow it
            else:
                sys.stdout.write(line)
            sys.stdout.flush()
        sys.stdout.write(held)
        sys.stdout.flush()
    print("─" * 52, file=sys.stderr, flush=True)
    return process.returncode, "".join(stdout)


def is_local_subject(name: str) -> bool:
    """A run of a checkout with no remote: its subject names no place to clone from (older runs: `local/<dir>`)."""
    return name == LOCAL_SUBJECT or name.startswith(LOCAL_SUBJECT + "/")


def _clone(source: str, commit: str | None, dest: Path) -> str:
    """
    Clone `source` (a local checkout or a git URL) into `dest` at `commit`; return its name for the record.


    Name: a URL is used as give, without any credentials. A local checkout is named after the `origin` remote,
    lacking which it's the LOCAL_SUBJECT. THe record never includes the checkout's directory name to avoid
    leaking host paths.

    Run (no `commit` passed): the checkout is the researcher's, it should have no uncommitted changes.

    Rerun (`commit` passed): the source may be a downloaded artifact, and might contain monitoring hooks like
    `core.fsmonitor` when using git status. Skip checking the status, and clone the repository directly through
    a commit.
    """
    if _is_url(source):
        name = source
    else:
        local = Path(source).resolve()
        if commit is None:
            # The researcher's own checkout; fsmonitor is still turned off, as status needs nothing from it.
            status = call(
                ["git", "-c", "core.fsmonitor=false", "-C", str(local), "status", "--porcelain"]
                + ["--untracked-files=all", "--", ".", EXCLUDE_BUNDLE]
            ).stdout
            if status:
                raise RunError(
                    f"the checkout has uncommitted changes or untracked files; commit or remove them:\n{status}"
                )
        remote = call(["git", "-C", str(local), "remote", "get-url", "origin"], check=False).stdout.strip()
        name, source = remote or LOCAL_SUBJECT, str(local)

    name = _sanitize_url(name)

    call(["git", "clone", "-q", source, str(dest)])
    if commit:
        call(["git", "-C", str(dest), "checkout", "-q", commit])
    return name
