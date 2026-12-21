"""run / verify / rerun, with a fake ``witness`` on PATH that runs the command and signs for real."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ed25519
from darnit_amber import cli
from darnit_amber import rerun as amber_rerun
from darnit_amber import run as amber_run
from darnit_amber.handlers import repro_run_verified_handler
from darnit_amber.tools import verify_amber_run
from darnit_amber.utils import PAYLOAD_TYPE, RunError, key_fingerprint, read_run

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
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/witness").write_text(f"#!{sys.executable}\n{FAKE_WITNESS}")
    (tmp_path / "bin/witness").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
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
