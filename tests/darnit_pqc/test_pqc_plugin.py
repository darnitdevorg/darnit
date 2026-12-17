"""Tests for the darnit-pqc plugin (#840)."""

from __future__ import annotations

import importlib.metadata
import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from darnit_pqc import PQCImplementation, get_framework_path, register
from darnit_pqc.catalog import CYCLONEDX_PRIMITIVES, lookup_algorithm
from darnit_pqc.cbom import build_cbom
from darnit_pqc.handlers import pqc_inventory_handler
from darnit_pqc.inventory import build_inventory
from darnit_pqc.mcp_tools import export_pqc_cbom
from darnit_pqc.opengrep_runner import OpengrepResult

from darnit.core.discovery import discover_implementations, get_implementation
from darnit.core.plugin import ComplianceImplementation
from darnit.server.factory import create_server
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus, get_sieve_handler_registry
from darnit.tools.audit import run_sieve_audit


def _has_scanner() -> bool:
    return bool(shutil.which("opengrep") or shutil.which("semgrep"))


class TestPQCPluginRegistration:
    """Verify plugin protocol, discovery, TOML loading, and ceiling invariant."""

    def test_implements_compliance_protocol(self) -> None:
        impl = register()
        assert isinstance(impl, PQCImplementation)
        assert isinstance(impl, ComplianceImplementation)
        assert impl.name == "pqc"
        assert impl.version == importlib.metadata.version("darnit-pqc")
        assert get_framework_path().is_file()

    def test_discovery_and_empty_ceiling(self) -> None:
        impls = discover_implementations()
        assert "pqc" in impls
        pqc_impl = get_implementation("pqc")
        assert pqc_impl is not None
        pqc_impl.register_handlers()

        info = get_sieve_handler_registry().get("pqc_inventory")
        assert info is not None
        assert info.plugin == "pqc"
        assert info.ceiling == frozenset()

    def test_mcp_server_registers_audit_list_and_export_tools(self) -> None:
        server = create_server(get_framework_path())
        tool_names = set(server._tool_manager._tools.keys())
        assert {"audit_pqc", "list_pqc_controls", "export_pqc_cbom"} <= tool_names


class TestPQ01OutcomesAndRules:
    """Verify section 3.0 outcomes: no PASS, INCONCLUSIVE for incomplete_evidence, ERROR for missing tool."""

    def test_missing_scanner_and_no_cbom_returns_error(self, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("import hashlib\nhashlib.sha256(b'x')\n", encoding="utf-8")

        with patch("darnit_pqc.inventory.run_opengrep", return_value=OpengrepResult(available=False)):
            result = pqc_inventory_handler({}, HandlerContext(local_path=str(tmp_path)))

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "missing_tool"
        assert result.evidence["reason"] == "no_scanner_available"

    def test_below_coverage_threshold_returns_inconclusive_not_warn(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("import hashlib\n", encoding="utf-8")
        (tmp_path / "b.rs").write_text("fn main() {}\n", encoding="utf-8")
        (tmp_path / "c.rs").write_text("fn helper() {}\n", encoding="utf-8")
        (tmp_path / "d.rs").write_text("fn other() {}\n", encoding="utf-8")

        og = OpengrepResult(available=True, findings=[], binary_used="opengrep", version="2.2.0")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=og):
            result = pqc_inventory_handler(
                {"coverage_threshold": 0.5},
                HandlerContext(local_path=str(tmp_path)),
            )

        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.error_class is None
        assert result.evidence["reason"] == "incomplete_evidence"
        assert result.evidence["coverage"]["coverage_ratio"] == 0.25

    def test_clean_scan_never_concludes_pass_and_writes_no_files(self, tmp_path: Path) -> None:
        (tmp_path / "crypto_use.py").write_text(
            "from cryptography.hazmat.primitives.asymmetric import rsa\n"
            "rsa.generate_private_key(public_exponent=65537, key_size=2048)\n",
            encoding="utf-8",
        )
        fake_findings = [
            {
                "check_id": "darnit.pqc.python.rsa",
                "path": str(tmp_path / "crypto_use.py"),
                "start": {"line": 2},
                "extra": {
                    "lines": "rsa.generate_private_key(public_exponent=65537, key_size=2048)",
                    "metadata": {"algorithm": "RSA"},
                },
            }
        ]
        og = OpengrepResult(available=True, findings=fake_findings, binary_used="opengrep", version="2.2.0")

        before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
        with patch("darnit_pqc.inventory.run_opengrep", return_value=og):
            results, _summary = run_sieve_audit(
                owner="",
                repo="",
                local_path=str(tmp_path),
                default_branch="main",
                framework_name="pqc",
                write_cache=False,
            )
        after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))

        assert before == after
        assert len(results) == 1
        r = results[0]
        assert r["id"] == "PQ-01"
        assert r["status"] != "PASS"
        assert r["evidence"]["asset_count"] == 1
        asset = r["evidence"]["assets"][0]
        assert asset["name"] == "RSA"
        assert asset["parameter_set"] == "2048"
        assert asset["primitive"] == "pke"
        assert asset["quantum_status"] == "vulnerable"

    def test_external_cbom_supplemented_even_without_scanner(self, tmp_path: Path) -> None:
        (tmp_path / "cbom.json").write_text(
            json.dumps(
                {
                    "bomFormat": "CycloneDX",
                    "specVersion": "1.6",
                    "components": [
                        {
                            "type": "cryptographic-asset",
                            "name": "ML-KEM-768",
                            "cryptoProperties": {
                                "assetType": "algorithm",
                                "oid": "2.16.840.1.101.3.4.4.2",
                                "algorithmProperties": {"primitive": "kem", "parameterSetIdentifier": "768"},
                            },
                            "evidence": {"occurrences": [{"location": "internal/kem.go", "line": 42}]},
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        with patch("darnit_pqc.inventory.run_opengrep", return_value=OpengrepResult(available=False)):
            inv = build_inventory(tmp_path)

        assert inv.error_class is None
        assert len(inv.assets) == 1
        assert inv.assets[0].name == "ML-KEM-768"
        assert inv.assets[0].primitive == "kem"
        assert inv.assets[0].occurrences[0].location == "internal/kem.go"

    def test_missing_directory_returns_not_found_error(self, tmp_path: Path) -> None:
        inv = build_inventory(tmp_path / "does-not-exist")
        assert inv.error_class == "not_found"
        assert inv.reason == "repository_not_found"

    def test_empty_repo_returns_incomplete_evidence_message(self, tmp_path: Path) -> None:
        (tmp_path / "README.md").write_text("# empty\n", encoding="utf-8")
        og = OpengrepResult(available=True, findings=[], binary_used="opengrep", version="2.2.0")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=og):
            result = pqc_inventory_handler({}, HandlerContext(local_path=str(tmp_path)))
        assert result.status == HandlerResultStatus.INCONCLUSIVE
        assert result.evidence["reason"] == "incomplete_evidence"
        assert "No recognized source files" in result.message

    def test_malformed_external_cbom_subfields_do_not_crash(self, tmp_path: Path) -> None:
        (tmp_path / "cbom.json").write_text(
            json.dumps(
                {
                    "bomFormat": "CycloneDX",
                    "specVersion": "1.6",
                    "components": [
                        {
                            "type": "cryptographic-asset",
                            "name": "RSA",
                            "cryptoProperties": {
                                "assetType": "algorithm",
                                "algorithmProperties": "invalid-type",
                            },
                            "evidence": "invalid-type",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with patch("darnit_pqc.inventory.run_opengrep", return_value=OpengrepResult(available=False)):
            inv = build_inventory(tmp_path)
        assert inv.error_class is None
        assert len(inv.assets) == 1
        assert inv.assets[0].name == "RSA"

    def test_asymmetric_vs_symmetric_key_size_detection(self) -> None:
        aes_256 = lookup_algorithm("AES", snippet="AES.new(key, 2048)")
        assert aes_256.parameter_set is None
        aes_gcm_256 = lookup_algorithm("AES-GCM", snippet="crypto.createCipheriv('aes-256-gcm', key, iv)")
        assert aes_gcm_256.parameter_set == "256"
        rsa_256 = lookup_algorithm("RSA", snippet="rsa.SignPKCS1v15(rand.Reader, priv, 256)")
        assert rsa_256.parameter_set is None


class TestCycloneDXCBOMExport:
    """Verify CycloneDX 1.6 CBOM generation, merge, and explicit output_path rules."""

    def test_export_requires_explicit_output_path(self, tmp_path: Path) -> None:
        reply = export_pqc_cbom(output_path="", local_path=str(tmp_path))
        assert reply.startswith("Error:")

    def test_export_refuses_directory_and_traversal_output_path(self, tmp_path: Path) -> None:
        (tmp_path / "docs").mkdir()
        dir_reply = export_pqc_cbom(output_path="docs", local_path=str(tmp_path))
        assert dir_reply.startswith("Error:")
        esc_reply = export_pqc_cbom(output_path="../outside.json", local_path=str(tmp_path))
        assert esc_reply.startswith("Error:")

    def test_export_writes_and_merges_preserving_software_components(self, tmp_path: Path) -> None:
        (tmp_path / "main.go").write_text("package main\nfunc f() { sha256.New() }\n", encoding="utf-8")
        out_file = tmp_path / "out" / "bom.json"
        out_file.parent.mkdir(parents=True)
        existing_bom = {
            "bomFormat": "CycloneDX",
            "specVersion": "1.6",
            "serialNumber": "urn:uuid:11111111-1111-4111-8111-111111111111",
            "version": 1,
            "components": [
                {"type": "library", "bom-ref": "pkg:golang/example/lib@1.0.0", "name": "lib", "version": "1.0.0"}
            ],
        }
        out_file.write_text(json.dumps(existing_bom), encoding="utf-8")

        fake_findings = [
            {
                "check_id": "darnit.pqc.go.sha256",
                "path": str(tmp_path / "main.go"),
                "start": {"line": 2},
                "extra": {"lines": "sha256.New()", "metadata": {"algorithm": "SHA-256"}},
            }
        ]
        og = OpengrepResult(available=True, findings=fake_findings, binary_used="opengrep", version="2.2.0")

        with patch("darnit_pqc.inventory.run_opengrep", return_value=og):
            res = json.loads(export_pqc_cbom(output_path="out/bom.json", local_path=str(tmp_path), merge=True))

        assert res["written"] is True
        assert res["merged"] is True
        saved = json.loads(out_file.read_text(encoding="utf-8"))
        assert saved["bomFormat"] == "CycloneDX"
        assert saved["specVersion"] == "1.6"
        assert saved["version"] == 2
        names = [c["name"] for c in saved["components"]]
        assert "lib" in names
        assert "SHA-256" in names
        for comp in saved["components"]:
            if comp["type"] == "cryptographic-asset" and comp["cryptoProperties"]["assetType"] == "algorithm":
                assert comp["cryptoProperties"]["algorithmProperties"]["primitive"] in CYCLONEDX_PRIMITIVES


@pytest.mark.skipif(not _has_scanner(), reason="opengrep/semgrep binary not installed on PATH")
class TestLiveOpengrepMultiLanguage:
    """End-to-end scan with real opengrep/semgrep binary across Python, Go, JS, and C snippets."""

    def test_real_scanner_detects_python_go_js_and_exports_cbom(self, tmp_path: Path) -> None:
        (tmp_path / "py_crypto.py").write_text(
            "import hashlib\n"
            "from cryptography.hazmat.primitives.asymmetric import rsa, ed25519\n"
            "hashlib.md5(b'legacy')\n"
            "rsa.generate_private_key(public_exponent=65537, key_size=2048)\n"
            "ed25519.Ed25519PrivateKey.generate()\n",
            encoding="utf-8",
        )
        (tmp_path / "go_crypto.go").write_text(
            "package main\n"
            'import ("crypto/ecdh"; "crypto/mlkem"; "crypto/mldsa"; "crypto/sha256")\n'
            "func main() {\n"
            "  _ = ecdh.X25519()\n"
            "  _, _ = mlkem.GenerateKey768()\n"
            "  _ = mldsa.MLDSA44()\n"
            "  _ = sha256.New()\n"
            "}\n",
            encoding="utf-8",
        )
        (tmp_path / "node_crypto.js").write_text(
            "const crypto = require('crypto');\n"
            "crypto.createCipheriv('aes-256-gcm', key, iv);\n"
            "const alg = { name: 'ECDSA', namedCurve: 'P-256' };\n",
            encoding="utf-8",
        )
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_ignored.py").write_text("import hashlib\nhashlib.md5(b'x')\n", encoding="utf-8")

        inv = build_inventory(tmp_path)
        assert inv.error_class is None
        assert inv.coverage["rule_errors"] == 0
        assert inv.coverage["files_scanned"] == 3
        assert inv.coverage["total_source_files"] == 3
        assert inv.coverage["coverage_ratio"] == 1.0
        found = {a.name for a in inv.assets}
        assert {"RSA", "Ed25519", "MD5", "X25519", "ML-KEM-768", "ML-DSA-44", "SHA-256", "AES-GCM", "ECDSA"} <= found

        cbom = build_cbom(inv, project_name="sample-repo")
        assert cbom["specVersion"] == "1.6"
        assert len(cbom["components"]) >= 9
