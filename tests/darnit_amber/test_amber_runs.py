"""run / verify / rerun, with a fake ``witness`` on PATH that runs the command and signs for real."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ed25519
from darnit_amber import cli
from darnit_amber import rerun as amber_rerun
from darnit_amber import run as amber_run
from darnit_amber.handlers import repro_run_verified_handler
from darnit_amber.tools import verify_amber_run
from darnit_amber.utils import PAYLOAD_TYPE, RunError, key_fingerprint, read_run, witness_attestations

from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus

# Runs the command, records its stdout and the files it changed, and signs with -k.
FAKE_WITNESS = """
import base64, hashlib, json, subprocess, sys
from pathlib import Path
from cryptography.hazmat.primitives import serialization

args = sys.argv[1:]
opt = lambda flag: args[args.index(flag) + 1]
def envelope(payload, ptype):
    key = serialization.load_pem_private_key(Path(opt("-k")).read_bytes(), None)
    sig = key.sign(b"DSSEv1 %d %s %d " % (len(ptype), ptype.encode(), len(payload)) + payload)
    return {"payloadType": ptype, "payload": base64.b64encode(payload).decode(), "signatures": [{"sig": base64.b64encode(sig).decode()}]}
def digests():
    return {p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in Path().rglob("*") if p.is_file() and ".git" not in p.parts}
if args[0] == "sign":
    Path(opt("-o")).write_text(json.dumps(envelope(Path(opt("-f")).read_bytes(), opt("-t"))))
else:
    cmd, before = args[args.index("--") + 1 :], digests()
    done = subprocess.run(cmd, capture_output=True, text=True)
    sys.stdout.write(done.stdout)
    products = {p: {"digest": {"sha256": d}} for p, d in digests().items() if before.get(p) != d}
    stmt = {"predicateType": "https://witness.dev/attestation-collection/v0.1", "predicate": {"attestations": [
        {"type": "https://witness.dev/attestations/product/v0.1", "attestation": products},
        {"type": "https://witness.dev/attestations/command-run/v0.1", "attestation": {"cmd": cmd, "stdout": done.stdout}}]}}
    Path(opt("-o")).write_text(json.dumps(envelope(json.dumps(stmt).encode(), "witness")))
"""


def _keypair(directory: Path) -> tuple[Path, Path]:
    private = ed25519.Ed25519PrivateKey.generate()
    key, pub = directory / "key.pem", directory / "key.pub"
    key.write_bytes(private.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    pub.write_bytes(private.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    return key, pub


@pytest.fixture
def amber(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An experiment in a git repository, a fake witness, a key pair, and one recorded run."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path_entries = [str(bin_dir)]
    if os.name == "nt":
        from tests.conftest_helpers import find_windows_sh, write_windows_python_exe

        witness_py = bin_dir / "witness.py"
        witness_py.write_text(FAKE_WITNESS, encoding="utf-8", newline="\n")
        write_windows_python_exe(bin_dir, "witness", witness_py)
        if not shutil.which("sh.exe") and (sh_exe := find_windows_sh()):
            path_entries.append(str(Path(sh_exe).parent))
    else:
        (bin_dir / "witness").write_text(f"#!{sys.executable}\n{FAKE_WITNESS}")
        (bin_dir / "witness").chmod(0o755)
    if existing_path := os.environ.get("PATH"):
        path_entries.append(existing_path)
    monkeypatch.setenv("PATH", os.pathsep.join(path_entries))
    monkeypatch.setattr(amber_rerun, "timestamps", lambda e: [{"signature": 0, "trusted": True}])
    key, pub = _keypair(tmp_path)

    art = tmp_path / "artifact"
    art.mkdir()
    (art / "exp.sh").write_text("mkdir -p results\necho answer=42 > results/out.txt\n")
    git = ["git", "-C", str(art), "-c", "user.name=t", "-c", "user.email=t@x"]
    subprocess.run(["git", "init", "-q", str(art)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)

    bundle = art / ".amber"
    first = amber_run.run(str(art), key, "sh exp.sh", bundle, results=["results/"], trace=False)
    return {"art": art, "key": key, "pub": pub, "bundle": bundle, "id": first["id"]}


def _tamper(amber, change) -> None:
    """Edit the statement inside the first run's signed envelope."""
    path = amber["bundle"] / "runs" / amber["id"] / "amber.intoto.json"
    envelope = json.loads(path.read_text())
    statement = json.loads(base64.b64decode(envelope["payload"]))
    change(statement)
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()
    path.write_text(json.dumps(envelope))


def test_a_run_is_recorded_and_verifies(amber):
    report = amber_rerun.verify(amber["bundle"], amber["id"], pubkey=amber["pub"])
    assert report["verified"], amber_rerun.failed(report)
    assert (amber["bundle"] / "runs" / amber["id"] / "outputs/results/out.txt").read_text() == "answer=42\n"


def test_verify_fails_a_changed_run_or_the_wrong_key(amber, tmp_path):
    (tmp_path / "other").mkdir()
    _, other = _keypair(tmp_path / "other")
    assert not amber_rerun.verify(amber["bundle"], amber["id"], pubkey=other)["verified"]

    _tamper(amber, lambda s: s["predicate"].update(exit_code=7))
    assert not amber_rerun.verify(amber["bundle"], amber["id"], pubkey=amber["pub"])["verified"]


def test_a_rerun_gets_the_same_results(amber):
    consent = lambda command, recipe: True  # noqa: E731
    result = amber_rerun.rerun(
        amber["bundle"],
        amber["id"],
        consent,
        key=amber["key"],
        pubkey=amber["pub"],
        source=str(amber["art"]),
        host_environment=True,
    )
    assert result["drift"] == []


def test_a_keyless_run_verifies_only_for_its_signer(amber, monkeypatch):
    """Sigstore is faked: the bundle verifies only for the identity and issuer that signed it."""

    class Token:
        identity, federated_issuer = "researcher@uni.edu", "https://github.com/login/oauth"

    def sign(statement, token):
        envelope = {"payload": base64.b64encode(statement).decode(), "payloadType": PAYLOAD_TYPE, "signatures": []}
        return {"dsseEnvelope": envelope, "signer": [token.identity, token.federated_issuer]}

    def check(bundle, identity, issuer):
        signed = bundle["signer"] == [identity, issuer]
        return base64.b64decode(bundle["dsseEnvelope"]["payload"]) if signed else None

    monkeypatch.setattr(amber_run, "identity_token", Token)
    monkeypatch.setattr(amber_run, "sign_keyless", sign)
    monkeypatch.setattr(amber_rerun, "verify_keyless", check)

    bundle = amber["art"] / ".amber-keyless"
    run_id = amber_run.run(str(amber["art"]), None, "sh exp.sh", bundle, results=["results/"], trace=False)["id"]
    assert amber_rerun.verify(bundle, run_id, identity=Token.identity, issuer=Token.federated_issuer)["verified"]
    assert not amber_rerun.verify(bundle, run_id, identity="someone@else.org", issuer=Token.federated_issuer)[
        "verified"
    ]


def test_the_audit_passes_only_a_verified_run_by_a_trusted_signer(amber):
    """repro_run_verified (control RE-02.03)."""
    ctx = HandlerContext(local_path=str(amber["art"]))
    trusted = {"trusted_keys": [key_fingerprint(amber["pub"])]}
    assert repro_run_verified_handler({}, ctx).status == HandlerResultStatus.INCONCLUSIVE  # no trusted signer
    assert repro_run_verified_handler(trusted, ctx).status == HandlerResultStatus.PASS

    _tamper(amber, lambda s: s["predicate"].update(exit_code=7))
    assert repro_run_verified_handler(trusted, ctx).status == HandlerResultStatus.FAIL


# Review of 2026-11-27: exit code, subject name, self-verification, a downloaded artifact's git config.


def test_a_rerun_that_exits_differently_is_drift(amber):
    statement = read_run(amber["bundle"], amber["id"])[0]
    same = {"outputs": dict(statement["predicate"]["outputs"]), "exit_code": 0, "lock": None}
    assert amber_rerun._compare(amber["id"], statement, None, same, None)["grade"] == "environment_not_compared"

    failing = same | {"exit_code": 1}
    comparison = amber_rerun._compare(amber["id"], statement, None, failing, None)
    assert comparison["drift"] == ["exit code: 1 (first run: 0)"]  # the same files, still drift
    assert comparison["grade"] == "drift"

    missing = same | {"outputs": {}}
    path = next(iter(statement["predicate"]["outputs"]))
    assert amber_rerun._compare(amber["id"], statement, None, missing, None)["drift"] == [f"{path}: missing"]


def test_a_checkout_without_a_remote_is_named_only_local(amber):
    statement = read_run(amber["bundle"], amber["id"])[0]
    assert statement["subject"][0]["name"] == "local"
    assert amber["art"].name not in json.dumps(statement)


def test_verify_and_rerun_need_the_signer_the_verifier_names(amber, capsys):
    bundle = str(amber["bundle"])
    assert cli.main(["verify", "--bundle", bundle]) == 1  # not checked against the bundle's own key.pub
    assert "--pubkey" in capsys.readouterr().err
    assert cli.main(["verify", "--bundle", bundle, "--pubkey", str(amber["pub"])]) == 0

    with pytest.raises(RunError, match="signer you expect"):
        amber_rerun.rerun(amber["bundle"], amber["id"], lambda c, r: True, source=str(amber["art"]))


def test_a_rerun_asks_before_running_in_an_image_too(monkeypatch):
    monkeypatch.setattr(sys, "stdin", open(os.devnull))  # not a terminal
    recipe = "FROM docker.io/library/debian:12\n"
    assert cli._consent(yes=False)("sh exp.sh", recipe) is False
    assert cli._consent(yes=False)("sh exp.sh", None) is False
    assert cli._consent(yes=True)("sh exp.sh", recipe) is True


def test_a_rerun_does_not_run_the_artifacts_git_hooks(amber, tmp_path):
    """A downloaded artifact's .git/config is not trusted: its core.fsmonitor must not run on this machine."""
    marker, hook = tmp_path / "fsmonitor-ran", tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    subprocess.run(["git", "-C", str(amber["art"]), "config", "core.fsmonitor", str(hook)], check=True)

    commit = read_run(amber["bundle"], amber["id"])[0]["subject"][0]["digest"]["gitCommit"]
    amber_run._clone(str(amber["art"]), commit, tmp_path / "clone")
    assert (tmp_path / "clone/exp.sh").is_file()
    assert not marker.exists()

    subprocess.run(["git", "-C", str(amber["art"]), "status"], capture_output=True)  # the hook is live
    if not marker.exists():
        pytest.skip("this git does not run core.fsmonitor on status")


def test_verify_is_an_mcp_tool_that_needs_the_signer(amber):
    art, bundle = str(amber["art"]), ".amber"
    refused = json.loads(verify_amber_run(art, bundle=bundle))
    assert refused["verified"] is False and "pubkey" in refused["error"]

    report = json.loads(verify_amber_run(art, bundle=bundle, pubkey=str(amber["pub"])))
    assert report["verified"] is True, report["failed"]

    outside = json.loads(verify_amber_run(art, bundle="../elsewhere", pubkey=str(amber["pub"])))
    assert outside["verified"] is False and "not inside" in outside["error"]


@pytest.mark.parametrize("command", ["run", "rerun"])
def test_a_run_cannot_be_made_without_a_timestamp(command):
    """A run signed with a key and no timestamp never verifies, so the CLI does not offer it (review of 2026-12-08)."""
    with pytest.raises(SystemExit) as exit_:
        cli.main([command, "--no-timestamp", "--", "true"] if command == "run" else [command, "--no-timestamp"])
    assert exit_.value.code == 2  # argparse: unrecognized argument


@pytest.mark.parametrize(
    "mutator",
    [
        lambda s: s.pop("subject", None),
        lambda s: s.__setitem__("subject", []),
        lambda s: s.__setitem__("subject", ["not-an-object"]),
        lambda s: s.pop("predicate", None),
        lambda s: s.__setitem__("predicate", None),
        lambda s: s["predicate"].__setitem__("witness", "bad-witness"),
        lambda s: s["predicate"]["witness"].pop("payload_sha256", None),
        lambda s: s["predicate"].__setitem__("command", 123),
        lambda s: s["predicate"].__setitem__("runner", "sh"),
        lambda s: s["predicate"].__setitem__("outputs", []),
        lambda s: s["predicate"].__setitem__("signing", None),
    ],
)
def test_malformed_statement_fails_safely_across_all_surfaces(amber, mutator, capsys):
    _tamper(amber, mutator)
    bundle, run_id, pub = amber["bundle"], amber["id"], amber["pub"]

    with pytest.raises(RunError, match="invalid statement"):
        read_run(bundle, run_id)

    with pytest.raises(RunError, match="invalid statement"):
        amber_rerun.verify(bundle, run_id, pubkey=pub)

    assert cli.main(["verify", "--bundle", str(bundle), run_id, "--pubkey", str(pub)]) == 1
    assert "invalid statement" in capsys.readouterr().err

    mcp_out = json.loads(verify_amber_run(str(amber["art"]), run_id=run_id, bundle=".amber", pubkey=str(pub)))
    assert mcp_out["verified"] is False
    assert "invalid statement" in mcp_out["error"]


def test_verify_commit_runs_isolates_malformed_run_and_verifies_valid_runs(amber, tmp_path):
    valid_statement = read_run(amber["bundle"], amber["id"])[0]
    commit = valid_statement["subject"][0]["digest"]["gitCommit"]
    shutil_dst = amber["bundle"] / "runs" / ("0" * 64)
    shutil_dst.mkdir()
    bad_stmt = {"predicateType": valid_statement["predicateType"], "subject": [], "predicate": None}
    bad_env = {
        "payload": base64.b64encode(json.dumps(bad_stmt).encode()).decode(),
        "payloadType": PAYLOAD_TYPE,
        "signatures": [],
    }
    (shutil_dst / "amber.intoto.json").write_text(json.dumps(bad_env))
    (shutil_dst / "witness.intoto.json").write_text(
        json.dumps({"payload": "", "payloadType": "witness", "signatures": []})
    )

    runs = amber_rerun.verify_commit_runs(amber["bundle"], commit)
    assert runs["0" * 64]["report"]["verified"] is False
    assert "error" in runs["0" * 64]["report"]
    assert runs[amber["id"]]["report"]["verified"] is True


def test_verify_commit_runs_ignores_non_run_directories(amber, tmp_path):
    valid_statement = read_run(amber["bundle"], amber["id"])[0]
    commit = valid_statement["subject"][0]["digest"]["gitCommit"]
    stray = amber["bundle"] / "runs" / "notes"
    stray.mkdir()
    (stray / "readme.txt").write_text("not a run")

    runs = amber_rerun.verify_commit_runs(amber["bundle"], commit)

    assert "notes" not in runs
    assert runs[amber["id"]]["report"]["verified"] is True


def test_credential_routing_ignores_untrusted_signing_method(amber, capsys, monkeypatch):
    bundle, run_id, pub = amber["bundle"], amber["id"], amber["pub"]
    monkeypatch.setattr(amber_rerun, "verify_keyless", lambda record, identity, issuer: None)

    # Tamper bundle to claim sigstore while caller explicitly verifies with --pubkey.
    _tamper(amber, lambda s: s["predicate"]["signing"].__setitem__("method", "sigstore"))
    report = amber_rerun.verify(bundle, run_id, pubkey=pub)
    assert report["verified"] is False
    assert report["signatures_verified"] is False
    assert cli.main(["verify", "--bundle", str(bundle), run_id, "--pubkey", str(pub)]) == 2
    mcp_res = json.loads(verify_amber_run(str(amber["art"]), run_id=run_id, bundle=".amber", pubkey=str(pub)))
    assert mcp_res["verified"] is False
    assert mcp_res["signatures_verified"] is False

    # Tamper bundle to claim key while caller explicitly verifies with keyless identity/issuer.
    _tamper(amber, lambda s: s["predicate"]["signing"].__setitem__("method", "key"))
    report_kl = amber_rerun.verify(bundle, run_id, identity="alice@example.com", issuer="https://accounts.google.com")
    assert report_kl["verified"] is False
    assert report_kl["signatures_verified"] is False
    assert (
        cli.main(
            [
                "verify",
                "--bundle",
                str(bundle),
                run_id,
                "--identity",
                "alice@example.com",
                "--issuer",
                "https://accounts.google.com",
            ]
        )
        == 2
    )
    mcp_kl = json.loads(
        verify_amber_run(
            str(amber["art"]),
            run_id=run_id,
            bundle=".amber",
            identity="alice@example.com",
            issuer="https://accounts.google.com",
        )
    )
    assert mcp_kl["verified"] is False
    assert mcp_kl["signatures_verified"] is False

    # Unknown signing.method and missing caller credentials must also fail verification.
    _tamper(amber, lambda s: s["predicate"]["signing"].__setitem__("method", "unknown-method"))
    assert amber_rerun.verify(bundle, run_id, pubkey=pub)["signatures_verified"] is False
    assert amber_rerun.verify(bundle, run_id)["verified"] is False
    capsys.readouterr()


@pytest.mark.parametrize(
    ("kwargs", "cli_flags", "expected_msg"),
    [
        (
            {"pubkey_arg": True, "identity": "alice@example.com"},
            ["--pubkey", "{pub}", "--identity", "alice@example.com"],
            "not both",
        ),
        (
            {"pubkey_arg": True, "issuer": "https://accounts.google.com"},
            ["--pubkey", "{pub}", "--issuer", "https://accounts.google.com"],
            "not both",
        ),
        (
            {"identity": "alice@example.com"},
            ["--identity", "alice@example.com"],
            "keyless verification",
        ),
        (
            {"issuer": "https://accounts.google.com"},
            ["--issuer", "https://accounts.google.com"],
            "keyless verification",
        ),
    ],
)
def test_mixed_and_partial_credentials_are_rejected_across_all_surfaces(
    amber, kwargs, cli_flags, expected_msg, capsys, monkeypatch
):
    bundle, run_id, pub = amber["bundle"], amber["id"], amber["pub"]

    def _forbid(*_a, **_kw):
        raise AssertionError("verification must not run on invalid credential combinations")

    monkeypatch.setattr(amber_rerun, "verify_keyless", _forbid)
    monkeypatch.setattr(amber_rerun, "timestamps", _forbid)
    monkeypatch.setattr(amber_rerun, "signature_ok", _forbid)

    verify_kwargs = {k: v for k, v in kwargs.items() if k != "pubkey_arg"}
    if kwargs.get("pubkey_arg"):
        verify_kwargs["pubkey"] = pub

    if expected_msg == "not both":
        with pytest.raises(RunError, match="not both"):
            amber_rerun.verify(bundle, run_id, **verify_kwargs)
    else:
        # verify() returns verified=False without triggering keyless/key crypto checks.
        res = amber_rerun.verify(bundle, run_id, **verify_kwargs)
        assert res["verified"] is False
        assert res["signatures_verified"] is False

    resolved_flags = [str(pub) if f == "{pub}" else f for f in cli_flags]
    assert cli.main(["verify", "--bundle", str(bundle), run_id, *resolved_flags]) == 1
    assert expected_msg in capsys.readouterr().err

    mcp_kwargs = {k: v for k, v in kwargs.items() if k != "pubkey_arg"}
    if kwargs.get("pubkey_arg"):
        mcp_kwargs["pubkey"] = str(pub)
    mcp_res = json.loads(verify_amber_run(str(amber["art"]), run_id=run_id, bundle=".amber", **mcp_kwargs))
    assert mcp_res["verified"] is False
    assert expected_msg in mcp_res["error"]


# Archive artifacts (issue #746 / PR #779)


def test_is_archive_and_url_sanitization(tmp_path):
    """_is_archive identifies archive extensions on paths and URLs; _sanitize_url strips secrets/queries."""
    assert amber_run._is_archive("https://zenodo.org/records/12345/files/artifact.zip?download=1") is True
    assert amber_run._is_archive("https://example.org/data.tar.gz#section") is True
    assert amber_run._is_archive("http://example.org/files/code.tgz") is True
    assert amber_run._is_archive("local/pkg.tar.bz2") is True
    assert amber_run._is_archive("pkg.tbz2") is True
    assert amber_run._is_archive("test.tar.xz") is True
    assert amber_run._is_archive("pkg.txz") is True
    assert amber_run._is_archive("pkg.tar") is True
    assert amber_run._is_archive("https://github.com/darnitdevorg/darnit.git") is False
    assert amber_run._is_archive("/path/to/git_repo") is False

    assert (
        amber_run._sanitize_url("https://user:s3cret@zenodo.org/records/1/files/a.zip?download=1#top")
        == "https://zenodo.org/records/1/files/a.zip"
    )
    assert amber_run._sanitize_url("ssh://git@github.com/org/repo.git") == "ssh://git@github.com/org/repo.git"
    for bad_url in (
        "http://example.org/pkg.tar.gz",
        "HTTP://example.org/pkg.tar.gz",
        "ssh://example.org/pkg.tar.gz",
        "file:///tmp/pkg.tar.gz",
    ):
        with pytest.raises(RunError, match="https://"):
            amber_run._download_url(bad_url, tmp_path / "out.tar.gz")

    redir = amber_run._HttpsOnlyRedirectHandler()
    req = urllib.request.Request("https://example.org/pkg.tar.gz")
    with pytest.raises(RunError, match="https://"):
        redir.redirect_request(req, io.BytesIO(), 302, "Found", {}, "http://example.org/pkg.tar.gz")
    next_req = redir.redirect_request(req, io.BytesIO(), 302, "Found", {}, "https://cdn.example.org/pkg.tar.gz")
    assert next_req is not None and next_req.full_url == "https://cdn.example.org/pkg.tar.gz"


def test_unpack_archive_blocks_traversal_symlinks_and_corrupt_files(tmp_path, monkeypatch):
    """Unpacking rejects traversal, escaping symlinks/hardlinks (3.12+ and 3.11 fallback), and corrupt archives."""
    zip_traversal = tmp_path / "slip.zip"
    with zipfile.ZipFile(zip_traversal, "w") as zf:
        zf.writestr("../../etc/passwd", "root:x:0:0\n")
    with pytest.raises(RunError, match="traversing outside destination"):
        amber_run._unpack_archive(zip_traversal, tmp_path / "d1")

    zip_win_traversal = tmp_path / "win-slip.zip"
    with zipfile.ZipFile(zip_win_traversal, "w") as zf:
        zf.writestr("sub\\..\\..\\evil.txt", "bad\n")
    with pytest.raises(RunError, match="traversing outside destination"):
        amber_run._unpack_archive(zip_win_traversal, tmp_path / "d2")

    zip_sym = tmp_path / "sym.zip"
    with zipfile.ZipFile(zip_sym, "w") as zf:
        zi = zipfile.ZipInfo("link")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
    with pytest.raises(RunError, match="symlink entry"):
        amber_run._unpack_archive(zip_sym, tmp_path / "d3")

    tar_sym = tmp_path / "sym.tar.gz"
    with tarfile.open(tar_sym, "w:gz") as tf:
        ti = tarfile.TarInfo("escape")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "../../etc/passwd"
        tf.addfile(ti)

    # Default (Python 3.12+ data_filter) rejects escaping symlinks.
    with pytest.raises(RunError, match="outside destination"):
        amber_run._unpack_archive(tar_sym, tmp_path / "d4")

    # Python 3.11 fallback (no tarfile.data_filter) must also reject escaping symlinks and special files.
    monkeypatch.delattr(tarfile, "data_filter", raising=False)
    with pytest.raises(RunError, match="escaping destination"):
        amber_run._unpack_archive(tar_sym, tmp_path / "d5")

    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"not a zip")
    with pytest.raises(RunError, match="failed to unpack bad.zip"):
        amber_run._unpack_archive(bad_zip, tmp_path / "d6")


def _install_inproc_witness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    products_factory=None,
    seen_argvs: list[list[str]] | None = None,
) -> tuple[Path, Path]:
    """Patch Witness subprocess calls in-process with real Ed25519 DSSE signing for OS-independent tests."""
    from cryptography.hazmat.primitives import serialization

    key, pub = _keypair(tmp_path)
    priv = serialization.load_pem_private_key(key.read_bytes(), None)

    def _envelope(payload: bytes, ptype: str) -> dict[str, object]:
        pae = b"DSSEv1 %d %s %d " % (len(ptype), ptype.encode(), len(payload)) + payload
        return {
            "payloadType": ptype,
            "payload": base64.b64encode(payload).decode(),
            "signatures": [{"sig": base64.b64encode(priv.sign(pae)).decode()}],
        }

    def fake_show(argv: list[str], cwd: Path) -> tuple[int, str]:
        if seen_argvs is not None:
            seen_argvs.append(argv)
        out_json = Path(argv[argv.index("-o") + 1])
        products = products_factory(cwd) if products_factory else {}
        stmt = {
            "predicateType": "https://witness.dev/attestation-collection/v0.1",
            "predicate": {
                "attestations": [
                    {"type": "https://witness.dev/attestations/product/v0.1", "attestation": products},
                    {
                        "type": "https://witness.dev/attestations/command-run/v0.1",
                        "attestation": {"cmd": argv[argv.index("--") + 1 :], "stdout": "\nAMBER_EXIT_CODE=0\n"},
                    },
                ]
            },
        }
        out_json.write_text(json.dumps(_envelope(json.dumps(stmt).encode(), "witness")))
        return 0, "\nAMBER_EXIT_CODE=0\n"

    def fake_call(cmd: list[str], **kw):
        if cmd[:2] == ["witness", "sign"]:
            unsigned = Path(cmd[cmd.index("-f") + 1]).read_bytes()
            signed_out = Path(cmd[cmd.index("-o") + 1])
            signed_out.write_text(json.dumps(_envelope(unsigned, cmd[cmd.index("-t") + 1])))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "a" * 40 + "\n", "")
        raise AssertionError(f"unexpected call: {cmd}")

    monkeypatch.setattr(amber_run, "find_executable", lambda name: "/usr/bin/witness" if name == "witness" else None)
    monkeypatch.setattr(amber_run, "_show_output", fake_show)
    monkeypatch.setattr(amber_run, "call", fake_call)
    monkeypatch.setattr(amber_rerun, "timestamps", lambda e: [{"signature": 0, "trusted": True}])
    return key, pub


def test_archive_runs_use_witness_product_attestor_and_dirs_named_zip_use_git(tmp_path, monkeypatch):
    """Archive runs pass ``--attestations product``; directories named ``*.zip`` still run git clone."""
    archive = tmp_path / "pkg.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("exp.sh", "echo ok\n")

    repo_named_zip = tmp_path / "repo.zip"
    repo_named_zip.mkdir()
    (repo_named_zip / "exp.sh").write_text("echo ok\n")

    seen_argvs: list[list[str]] = []
    key, _ = _install_inproc_witness(tmp_path, monkeypatch, seen_argvs=seen_argvs)

    seen = amber_run.observe(str(archive), "sh exp.sh", key, tmp_path / "c1", trace=False)
    assert seen["commit"] is None and seen["archive_sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert seen["subject"] == amber_run.LOCAL_SUBJECT
    att_idx = seen_argvs[0].index("--attestations")
    assert seen_argvs[0][att_idx + 1] == "product"

    # A directory whose name ends in .zip must still take the git checkout path, not the archive path.
    cloned_calls: list[str] = []

    def fake_clone(source: str, commit: str | None, dest: Path) -> str:
        cloned_calls.append(source)
        dest.mkdir(parents=True, exist_ok=True)
        return amber_run.LOCAL_SUBJECT

    monkeypatch.setattr(amber_run, "_clone", fake_clone)
    git_seen = amber_run.observe(str(repo_named_zip), "sh exp.sh", key, tmp_path / "c2", trace=False)
    assert cloned_calls == [str(repo_named_zip)]
    assert git_seen["archive_sha256"] is None and git_seen["commit"] == "a" * 40
    att_idx_git = seen_argvs[1].index("--attestations")
    assert seen_argvs[1][att_idx_git + 1] == "git"


class _FakeHttpsResp(io.BytesIO):
    code = 200
    msg = "OK"

    def __init__(self, payload: bytes, final_url: str) -> None:
        super().__init__(payload)
        self._final_url = final_url

    def info(self) -> dict[str, str]:
        return {}

    def geturl(self) -> str:
        return self._final_url


def test_archive_run_verify_rerun_end_to_end_inproc(tmp_path, monkeypatch):
    """Exercise archive run, verify, verify_commit_runs skip, HTTPS subject scrubbing, and rerun mismatch."""
    zip_v1 = tmp_path / "v1.zip"
    with zipfile.ZipFile(zip_v1, "w") as zf:
        zf.writestr("exp.sh", "echo v=1\n")

    zip_v2 = tmp_path / "v2.zip"
    with zipfile.ZipFile(zip_v2, "w") as zf:
        zf.writestr("exp.sh", "echo v=2\n")

    def write_products(cwd: Path) -> dict[str, object]:
        out = cwd / "results" / "out.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        data = b"result=42\n"
        out.write_bytes(data)
        return {"results/out.txt": {"digest": {"sha256": hashlib.sha256(data).hexdigest()}}}

    key, pub = _install_inproc_witness(tmp_path, monkeypatch, products_factory=write_products)
    bundle = tmp_path / "inproc-bundle"

    recorded = amber_run.run(str(zip_v1), key, "sh exp.sh", bundle, results=["results/"], trace=False)
    stmt = read_run(bundle, recorded["id"])[0]
    expected_sha = hashlib.sha256(zip_v1.read_bytes()).hexdigest()
    assert stmt["subject"] == [{"name": "local", "digest": {"sha256": expected_sha}}]
    assert amber_rerun.verify(bundle, recorded["id"], pubkey=pub)["verified"] is True
    assert amber_rerun.verify_commit_runs(bundle, "f" * 40) == {}

    rerun_ok = amber_rerun.rerun(
        bundle,
        recorded["id"],
        lambda c, r: True,
        key=key,
        pubkey=pub,
        source=str(zip_v1),
        host_environment=True,
    )
    assert rerun_ok["drift"] == []

    with pytest.raises(RunError, match="archive digest differs from bundle"):
        amber_rerun.rerun(
            bundle, recorded["id"], lambda c, r: True, pubkey=pub, source=str(zip_v2), host_environment=True
        )

    # HTTPS archive downloads scrub credentials/query/fragment from subject, while HTTP is refused.
    tar_path = tmp_path / "remote.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        data = b"echo net=ok\n"
        ti = tarfile.TarInfo("exp.sh")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    tar_bytes = tar_path.read_bytes()

    monkeypatch.setattr(
        urllib.request.HTTPSHandler,
        "https_open",
        lambda self, req: _FakeHttpsResp(tar_bytes, req.full_url),
    )
    https_url = "https://user:token@example.org/files/remote.tar.gz?download=1#top"
    https_bundle = tmp_path / "https-inproc-bundle"
    https_recorded = amber_run.run(https_url, key, "sh exp.sh", https_bundle, results=["results/"], trace=False)
    https_stmt = read_run(https_bundle, https_recorded["id"])[0]
    assert https_stmt["subject"] == [
        {
            "name": "https://example.org/files/remote.tar.gz",
            "digest": {"sha256": hashlib.sha256(tar_bytes).hexdigest()},
        }
    ]
    assert amber_rerun.verify(https_bundle, https_recorded["id"], pubkey=pub)["verified"] is True

    with pytest.raises(RunError, match="https://"):
        amber_run.run(
            "http://example.org/files/remote.tar.gz",
            key,
            "sh exp.sh",
            tmp_path / "http-refused",
            results=["results/"],
            trace=False,
        )


def test_cli_archive_bundle_path_and_rerun_source_default(tmp_path, monkeypatch):
    """CLI places default .amber beside local archive files and omits cwd default on archive rerun."""
    archive = tmp_path / "exp.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("exp.sh", "true\n")

    recorded_calls: list[dict[str, object]] = []

    def fake_run(source, key, command, bundle, **kw):
        recorded_calls.append({"source": source, "bundle": bundle})
        return {"id": "a" * 64, "statement": {"predicate": {"outputs": {}}}}

    monkeypatch.setattr(cli, "run", fake_run)
    assert cli.main(["run", str(archive), "--", "sh", "exp.sh"]) == 0
    assert recorded_calls[0]["bundle"] == tmp_path / ".amber"

    # Archive rerun without --source must pass source=None (not bundle.parent directory).
    rerun_sources: list[str | None] = []
    bundle_dir = tmp_path / ".amber"
    run_id = "b" * 64
    archive_stmt = {
        "subject": [{"name": "local", "digest": {"sha256": "c" * 64}}],
        "predicate": {"signing": {"method": "key", "key_fingerprint": "sha256:00"}},
    }
    monkeypatch.setattr(cli, "newest_run", lambda b: run_id)
    monkeypatch.setattr(cli, "read_run", lambda b, rid: (archive_stmt, {}, {}))

    def fake_rerun(bundle, rid, consent, **kw):
        rerun_sources.append(kw["source"])
        raise RunError("need --source")

    monkeypatch.setattr(cli, "rerun", fake_rerun)
    pub = tmp_path / "k.pub"
    pub.write_text("dummy")
    assert cli.main(["rerun", "--bundle", str(bundle_dir), "--pubkey", str(pub), "--yes"]) == 1
    assert rerun_sources == [None]


def test_run_and_verify_zip_and_tar_gz_archives(amber, tmp_path):
    """darnit-amber run accepts zip/tar.gz archives, records sha256 + local subject, and verify passes (#746)."""
    zip_path = tmp_path / "experiment.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zi = zipfile.ZipInfo("exp.sh")
        zi.external_attr = 0o100755 << 16
        zf.writestr(zi, "mkdir -p results\necho metric=100 > results/out.txt\n")

    zip_bundle = tmp_path / "zip-bundle"
    res_zip = amber_run.run(str(zip_path), amber["key"], "sh exp.sh", zip_bundle, results=["results/"], trace=False)
    stmt_zip, _, witness_zip = read_run(zip_bundle, res_zip["id"])
    expected_zip_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()

    assert stmt_zip["subject"] == [{"name": "local", "digest": {"sha256": expected_zip_sha}}]
    assert "git" not in witness_attestations(witness_zip)
    assert amber_rerun.verify(zip_bundle, res_zip["id"], pubkey=amber["pub"])["verified"] is True
    # verify_commit_runs safely skips archive runs (no gitCommit in subject digest).
    assert amber_rerun.verify_commit_runs(zip_bundle, "d" * 40) == {}

    tar_path = tmp_path / "experiment.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        data = b"mkdir -p results\necho metric=200 > results/out.txt\n"
        ti = tarfile.TarInfo("exp.sh")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))

    tar_bundle = tmp_path / "tar-bundle"
    res_tar = amber_run.run(str(tar_path), amber["key"], "sh exp.sh", tar_bundle, results=["results/"], trace=False)
    stmt_tar = read_run(tar_bundle, res_tar["id"])[0]
    expected_tar_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    assert stmt_tar["subject"] == [{"name": "local", "digest": {"sha256": expected_tar_sha}}]
    assert amber_rerun.verify(tar_bundle, res_tar["id"], pubkey=amber["pub"])["verified"] is True


def test_run_archive_over_https_url_strips_query_and_rejects_http(amber, tmp_path, monkeypatch):
    """HTTPS archive URL is fetched and query-scrubbed in subject; plain http:// is refused (#746)."""
    tar_path = tmp_path / "served.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        data = b"mkdir -p results\necho net=ok > results/out.txt\n"
        ti = tarfile.TarInfo("exp.sh")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    payload = tar_path.read_bytes()

    monkeypatch.setattr(
        urllib.request.HTTPSHandler,
        "https_open",
        lambda self, req: _FakeHttpsResp(payload, req.full_url),
    )

    url = "https://example.org/files/served.tar.gz?download=1"
    bundle = tmp_path / "https-bundle"
    recorded = amber_run.run(url, amber["key"], "sh exp.sh", bundle, results=["results/"], trace=False)
    stmt = read_run(bundle, recorded["id"])[0]
    assert stmt["subject"] == [
        {
            "name": "https://example.org/files/served.tar.gz",
            "digest": {"sha256": hashlib.sha256(payload).hexdigest()},
        }
    ]
    assert amber_rerun.verify(bundle, recorded["id"], pubkey=amber["pub"])["verified"] is True

    with pytest.raises(RunError, match="https://"):
        amber_run.run(
            "http://127.0.0.1/files/served.tar.gz",
            amber["key"],
            "sh exp.sh",
            tmp_path / "http-bundle",
            results=["results/"],
            trace=False,
        )


def test_rerun_archive_matches_and_refuses_mismatch_or_missing_source(amber, tmp_path):
    """Archive rerun succeeds on matching digest, refuses differing digest before consent, and requires --source."""
    zip_v1 = tmp_path / "v1.zip"
    with zipfile.ZipFile(zip_v1, "w") as zf:
        zf.writestr("exp.sh", "mkdir -p results\necho answer=7 > results/out.txt\n")

    zip_v2 = tmp_path / "v2.zip"
    with zipfile.ZipFile(zip_v2, "w") as zf:
        zf.writestr("exp.sh", "mkdir -p results\necho answer=8 > results/out.txt\n")

    bundle = tmp_path / "archive-rerun-bundle"
    first = amber_run.run(str(zip_v1), amber["key"], "sh exp.sh", bundle, results=["results/"], trace=False)

    # Matching archive reproduces without drift.
    res = amber_rerun.rerun(
        bundle,
        first["id"],
        lambda cmd, recipe: True,
        key=amber["key"],
        pubkey=amber["pub"],
        source=str(zip_v1),
        host_environment=True,
    )
    assert res["drift"] == []

    # Missing --source on local archive refuses before prompting consent.
    consent_called = False

    def fail_if_prompted(cmd, recipe):
        nonlocal consent_called
        consent_called = True
        return True

    with pytest.raises(RunError, match="pass --source"):
        amber_rerun.rerun(
            bundle, first["id"], fail_if_prompted, pubkey=amber["pub"], source=None, host_environment=True
        )
    assert consent_called is False

    # Modified archive is refused by digest before executing anything.
    with pytest.raises(RunError, match="archive digest differs from bundle"):
        amber_rerun.rerun(
            bundle, first["id"], lambda c, r: True, pubkey=amber["pub"], source=str(zip_v2), host_environment=True
        )


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["run", "--", "sh", "-c", "echo hi && echo bye"], "echo hi && echo bye"),
        (["run", "--", "sh", "-c", "echo $1", "arg0", "arg1"], "sh -c 'echo $1' arg0 arg1"),
        (["run", "--", "python", "run.py", "--flag"], "python run.py --flag"),
    ],
)
def test_run_unwraps_bare_sh_c_command(monkeypatch, tmp_path, argv, expected):
    """`darnit-amber run -- sh -c 'cmd'` unwraps the redundant `sh -c` wrapper while preserving positional args."""
    recorded: list[str] = []

    def fake_run(source, key, command, bundle, **kwargs):
        recorded.append(command)
        return {"id": "0" * 64, "statement": {"predicate": {"outputs": {}}}}

    monkeypatch.setattr(cli, "run", fake_run)
    assert cli.main([*argv[:1], "--output", str(tmp_path / ".amber"), *argv[1:]]) == 0
    assert recorded == [expected]
