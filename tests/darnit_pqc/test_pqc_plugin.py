"""Tests for the darnit-pqc plugin (#840)."""

from __future__ import annotations

import importlib.metadata
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from darnit_pqc import PQCImplementation, get_framework_path, register
from darnit_pqc.catalog import _CATALOG, CYCLONEDX_PRIMITIVES, lookup_algorithm
from darnit_pqc.cbom import build_cbom, merge_cbom
from darnit_pqc.handlers import pqc_inventory_handler
from darnit_pqc.inventory import _rules_dir, build_inventory
from darnit_pqc.mcp_tools import export_pqc_cbom
from darnit_pqc.opengrep_runner import OpengrepResult, _detect_binary, run_opengrep

from darnit.core.discovery import discover_implementations, get_implementation
from darnit.core.executables import find_executable
from darnit.core.plugin import ComplianceImplementation
from darnit.server.factory import create_server
from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus, get_sieve_handler_registry
from darnit.tools.audit import run_sieve_audit


def _has_scanner() -> bool:
    return bool(find_executable("opengrep") or find_executable("semgrep"))


NO_SCANNER = OpengrepResult(available=False, error_class="missing_tool", degraded_reason="not installed")


def _scan(*paths: str, **kwargs: object) -> OpengrepResult:
    """A completed scan that read ``paths``."""
    return OpengrepResult(available=True, paths_scanned=paths, binary_used="opengrep", version="2.2.0", **kwargs)


def _bom(*components: object) -> str:
    return json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6", "components": list(components)})


def _crypto_component(name: str = "RSA", **crypto_properties: object) -> dict[str, object]:
    return {
        "type": "cryptographic-asset",
        "name": name,
        "cryptoProperties": {"assetType": "algorithm", **crypto_properties},
    }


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

        with patch("darnit_pqc.inventory.run_opengrep", return_value=NO_SCANNER):
            result = pqc_inventory_handler({}, HandlerContext(local_path=str(tmp_path)))

        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "missing_tool"
        assert result.evidence["reason"] == "no_scanner_available"

    def test_below_coverage_threshold_returns_inconclusive_not_warn(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("import hashlib\n", encoding="utf-8")
        (tmp_path / "b.rs").write_text("fn main() {}\n", encoding="utf-8")
        (tmp_path / "c.rs").write_text("fn helper() {}\n", encoding="utf-8")
        (tmp_path / "d.rs").write_text("fn other() {}\n", encoding="utf-8")

        with patch("darnit_pqc.inventory.run_opengrep", return_value=_scan("a.py")):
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
        og = _scan("crypto_use.py", findings=fake_findings)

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

        with patch("darnit_pqc.inventory.run_opengrep", return_value=NO_SCANNER):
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
        with patch("darnit_pqc.inventory.run_opengrep", return_value=_scan()):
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
        with patch("darnit_pqc.inventory.run_opengrep", return_value=NO_SCANNER):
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


class TestCoverageAndSources:
    """What counts as coverage, and what counts as a source."""

    @pytest.mark.parametrize(
        ("text", "skipped"),
        [
            ("{not json", "unreadable"),
            ("[" * 200_000, "unreadable"),
            (json.dumps({"components": []}), "not_cyclonedx"),
            (_bom(), "no_cryptographic_assets"),
            (_bom({"type": "library", "name": "requests"}), "no_cryptographic_assets"),
            (json.dumps({"bomFormat": "CycloneDX", "components": 5}), "no_cryptographic_assets"),
            (_bom(_crypto_component(assetType=["algorithm"])), "no_cryptographic_assets"),
        ],
        ids=[
            "not-json",
            "deep-nesting",
            "not-cyclonedx",
            "empty",
            "libraries-only",
            "bad-components",
            "bad-asset-type",
        ],
    )
    def test_bom_without_assets_does_not_stand_in_for_the_scanner(
        self, tmp_path: Path, text: str, skipped: str
    ) -> None:
        (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "cbom.json").write_text(text, encoding="utf-8")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=NO_SCANNER):
            result = pqc_inventory_handler({}, HandlerContext(local_path=str(tmp_path)))
        assert result.status == HandlerResultStatus.ERROR
        assert result.error_class == "missing_tool"
        assert result.evidence["coverage"]["external_cboms_read"] == []
        assert result.evidence["coverage"]["external_cboms_skipped"] == {"cbom.json": skipped}

    def test_external_cbom_adds_assets_but_not_coverage(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        for i in range(9):
            (tmp_path / f"r{i}.rs").write_text("fn f() {}\n", encoding="utf-8")
        (tmp_path / "cbom.json").write_text(_bom(_crypto_component()), encoding="utf-8")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=_scan("a.py")):
            inv = build_inventory(tmp_path)
        assert [a.name for a in inv.assets] == ["RSA"]
        assert inv.coverage["coverage_ratio"] == 0.1
        assert inv.reason == "incomplete_evidence"

    def test_external_values_outside_the_schema_are_dropped(self, tmp_path: Path) -> None:
        component = _crypto_component(
            "RSA",
            oid=["1.2"],
            algorithmProperties={
                "primitive": {"x": 1},
                "mode": "sideways",
                "cryptoFunctions": ["sign", "dance", 3],
                "nistQuantumSecurityLevel": 99,
            },
        )
        component["evidence"] = {"occurrences": [{"location": "a.c", "line": True}, {"location": 7}, "x"]}
        (tmp_path / "cbom.json").write_text(_bom({"type": "library", "components": [component]}), encoding="utf-8")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=NO_SCANNER):
            (asset,) = build_inventory(tmp_path).assets
        assert asset.oid == "1.2.840.113549.1.1.1"
        assert (asset.primitive, asset.mode, asset.crypto_functions) == ("pke", None, ("sign",))
        assert asset.nist_quantum_security_level == 0
        assert [(o.location, o.line) for o in asset.occurrences] == [("a.c", None)]

    def test_only_first_party_files_read_in_full_count_as_scanned(self, tmp_path: Path) -> None:
        for name in ("a.py", "b.py", "c.py", "d.py"):
            (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
        og = _scan("a.py", "b.py", "tests/one.py", "tests/two.py", files_with_errors=("b.py",), rule_errors=[])
        with patch("darnit_pqc.inventory.run_opengrep", return_value=og):
            inv = build_inventory(tmp_path)
        assert inv.coverage["files_scanned"] == 1
        assert inv.coverage["coverage_ratio"] == 0.25
        assert inv.coverage["files_with_errors"] == ["b.py"]
        assert inv.reason == "incomplete_evidence"

    def test_scanner_that_reports_no_scanned_files_is_not_full_coverage(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=_scan()):
            inv = build_inventory(tmp_path)
        assert inv.coverage["coverage_ratio"] == 0.0
        assert inv.reason == "incomplete_evidence"

    def test_failed_scan_reports_the_runner_error_class(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        og = OpengrepResult(available=True, degraded_reason="opengrep timed out after 1s", error_class="timeout")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=og):
            inv = build_inventory(tmp_path)
        assert (inv.reason, inv.error_class) == ("scanner_error", "timeout")

    def test_key_size_is_read_from_the_source_when_the_scanner_withholds_it(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("import x\nrsa.generate_private_key(\n  key_size=3072)\n", encoding="utf-8")
        finding = {
            "check_id": "darnit.pqc.python.rsa",
            "path": "a.py",
            "start": {"line": 2},
            "end": {"line": 3},
            "extra": {"lines": "requires login", "metadata": {"algorithm": "RSA"}},
        }
        with patch("darnit_pqc.inventory.run_opengrep", return_value=_scan("a.py", findings=[finding])):
            (asset,) = build_inventory(tmp_path).assets
        assert asset.parameter_set == "3072"

    def test_scanner_inside_the_repository_is_not_used(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("opengrep", "semgrep"):
            planted = tmp_path / (f"{name}.exe" if sys.platform == "win32" else name)
            planted.write_text("#!/bin/sh\n", encoding="utf-8")
            planted.chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path))
        monkeypatch.chdir(tmp_path)
        assert _detect_binary(tmp_path) is None
        assert run_opengrep(tmp_path, _rules_dir()).available is False


class TestCatalog:
    """Identifiers must name exactly the algorithm they are attached to."""

    @pytest.mark.parametrize(
        "name", ["ML-KEM", "ML-DSA", "SLH-DSA", "Kyber", "Dilithium", "EdDSA", "HMAC", "HKDF", "AES"]
    )
    def test_generic_names_carry_no_oid_and_no_guessed_parameters(self, name: str) -> None:
        spec = lookup_algorithm(name)
        assert (spec.name, spec.oid, spec.parameter_set) == (name, None, None)

    @pytest.mark.parametrize(
        ("name", "oid", "category"),
        [
            ("ML-KEM-512", "2.16.840.1.101.3.4.4.1", 1),
            ("ML-KEM-768", "2.16.840.1.101.3.4.4.2", 3),
            ("ML-KEM-1024", "2.16.840.1.101.3.4.4.3", 5),
            ("ML-DSA-44", "2.16.840.1.101.3.4.3.17", 2),
            ("ML-DSA-65", "2.16.840.1.101.3.4.3.18", 3),
            ("ML-DSA-87", "2.16.840.1.101.3.4.3.19", 5),
            ("SLH-DSA-SHA2-128s", "2.16.840.1.101.3.4.3.20", 1),
            ("SLH-DSA-SHA2-256f", "2.16.840.1.101.3.4.3.25", 5),
            ("SLH-DSA-SHAKE-128s", "2.16.840.1.101.3.4.3.26", 1),
            ("SLH-DSA-SHAKE-192f", "2.16.840.1.101.3.4.3.29", 3),
            ("SLH-DSA-SHAKE-256f", "2.16.840.1.101.3.4.3.31", 5),
        ],
    )
    def test_post_quantum_identifiers(self, name: str, oid: str, category: int) -> None:
        spec = lookup_algorithm(name)
        assert (spec.name, spec.oid, spec.nist_quantum_security_level) == (name, oid, category)
        assert spec.quantum_status == "pqc_standardized"

    @pytest.mark.parametrize(
        ("size", "oid"),
        [("128", "2.16.840.1.101.3.4.1.6"), ("192", "2.16.840.1.101.3.4.1.26"), ("256", "2.16.840.1.101.3.4.1.46")],
    )
    def test_aes_gcm_oid_follows_the_key_size(self, size: str, oid: str) -> None:
        for spec in (
            lookup_algorithm(f"AES-{size}-GCM"),
            lookup_algorithm("AES-GCM", snippet=f"createCipheriv('aes-{size}-gcm', k, iv)"),
        ):
            assert (spec.name, spec.parameter_set, spec.oid) == ("AES-GCM", size, oid)

    def test_unknown_name_is_resolved_by_its_oid(self) -> None:
        assert lookup_algorithm("my-kem", metadata={"oid": "2.16.840.1.101.3.4.4.2"}).name == "ML-KEM-768"

    def test_every_rule_names_a_catalog_algorithm(self) -> None:
        rules = [r for f in sorted(_rules_dir().glob("*.yaml")) for r in yaml.safe_load(f.read_text("utf-8"))["rules"]]
        assert len({r["id"] for r in rules}) == len(rules)
        known = {spec.name for spec in _CATALOG.values()}
        assert {r["metadata"]["algorithm"] for r in rules} <= known


class TestCycloneDXCBOMExport:
    """Verify CycloneDX 1.6 CBOM generation, merge, and explicit output_path rules."""

    def test_export_without_output_path_returns_the_cbom_and_writes_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=_scan("a.py")):
            bom = json.loads(export_pqc_cbom(local_path=str(tmp_path)))
        assert bom["specVersion"] == "1.6"
        assert [p.name for p in tmp_path.iterdir()] == ["a.py"]

    def test_export_refuses_an_empty_path_and_a_merge_without_one(self, tmp_path: Path) -> None:
        assert export_pqc_cbom(output_path="", local_path=str(tmp_path)).startswith("Error:")
        assert export_pqc_cbom(local_path=str(tmp_path), merge=True).startswith("Error:")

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
        og = _scan("main.go", findings=fake_findings)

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

    def test_export_does_not_replace_a_file_that_is_not_a_bom(self, tmp_path: Path) -> None:
        for name, text in (("README.md", "# keep\n"), ("package.json", "{}")):
            (tmp_path / name).write_text(text, encoding="utf-8")
            assert export_pqc_cbom(output_path=name, local_path=str(tmp_path)).startswith("Error:")
            assert (tmp_path / name).read_text(encoding="utf-8") == text

    @pytest.mark.parametrize(
        "changes", [{"specVersion": "1.7"}, {"specVersion": ["1.6"]}, {"metadata": "x"}, {"components": {}}]
    )
    def test_merge_refuses_a_bom_it_cannot_keep_valid(self, tmp_path: Path, changes: dict[str, object]) -> None:
        text = json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6", **changes})
        (tmp_path / "bom.json").write_text(text, encoding="utf-8")
        assert export_pqc_cbom(output_path="bom.json", local_path=str(tmp_path), merge=True).startswith("Error:")
        assert (tmp_path / "bom.json").read_text(encoding="utf-8") == text

    def test_invalid_threshold_is_an_error_message(self, tmp_path: Path) -> None:
        reply = export_pqc_cbom(output_path="out.json", local_path=str(tmp_path), coverage_threshold=2)
        assert reply.startswith("Error:")
        assert not (tmp_path / "out.json").exists()

    def test_repeated_export_drops_assets_no_longer_in_the_code(self, tmp_path: Path) -> None:
        def finding(algorithm: str) -> OpengrepResult:
            found = {
                "check_id": "r",
                "path": "a.py",
                "start": {"line": 1},
                "extra": {"metadata": {"algorithm": algorithm}},
            }
            return _scan("a.py", findings=[found])

        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "cbom.json").write_text(
            _bom({"type": "library", "name": "lib"}, _crypto_component("RSA")), encoding="utf-8"
        )
        for algorithm in ("MD5", "SHA-256"):
            with patch("darnit_pqc.inventory.run_opengrep", return_value=finding(algorithm)):
                export_pqc_cbom(output_path="cbom.json", local_path=str(tmp_path), merge=True)
        saved = json.loads((tmp_path / "cbom.json").read_text(encoding="utf-8"))
        assert [c["name"] for c in saved["components"]] == ["lib", "RSA", "SHA-256"]

        # An audit reads the project's own entry and not the exported one.
        with patch("darnit_pqc.inventory.run_opengrep", return_value=NO_SCANNER):
            assert [a.name for a in build_inventory(tmp_path).assets] == ["RSA"]

    def test_incomplete_inventory_is_marked_in_the_cbom(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
        with patch("darnit_pqc.inventory.run_opengrep", return_value=_scan()):
            bom = build_cbom(build_inventory(tmp_path))
        status = {"name": "darnit:pqc:inventory-status", "value": "incomplete_evidence"}
        assert status in bom["metadata"]["properties"]
        assert status in merge_cbom({"bomFormat": "CycloneDX"}, bom)["metadata"]["properties"]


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

    def test_unparsable_file_keeps_the_other_findings(self, tmp_path: Path) -> None:
        (tmp_path / "good.py").write_text("import hashlib\nhashlib.md5(b'x')\n", encoding="utf-8")
        (tmp_path / "bad.py").write_text("def f(:\n  hashlib.sha1(\n", encoding="utf-8")
        inv = build_inventory(tmp_path)
        assert inv.error_class is None
        assert "MD5" in {a.name for a in inv.assets}
        assert inv.coverage["files_with_errors"] == ["bad.py"]
        assert inv.coverage["coverage_ratio"] == 0.5

    def test_nosemgrep_comment_does_not_hide_a_finding(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("import hashlib\nhashlib.md5(b'x')  # nosemgrep\n", encoding="utf-8")
        assert [a.name for a in build_inventory(tmp_path).assets] == ["MD5"]

    @pytest.mark.parametrize(
        ("filename", "source", "expected"),
        [
            (
                "a.py",
                "from cryptography.hazmat.primitives.asymmetric import ec, mldsa\n"
                "from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PrivateKey\n"
                "from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey\n"
                "from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey\n"
                "ec.generate_private_key(ec.SECP384R1())\n"
                "mldsa.MLDSA65PrivateKey.generate()\n"
                "MLKEM768PrivateKey.generate()\n"
                "Ed25519PrivateKey.generate()\n"
                "X25519PrivateKey.generate()\n",
                {"EC", "ML-DSA-65", "ML-KEM-768", "Ed25519", "X25519"},
            ),
            (
                "a.go",
                "package main\n"
                'import ("crypto/mldsa"; "crypto/mlkem"; "github.com/cloudflare/circl/sign/mldsa/mldsa87")\n'
                "func main() {\n  mldsa.GenerateKey(mldsa.MLDSA65())\n  mlkem.GenerateKey1024()\n"
                "  mlkem.NewDecapsulationKey768(seed)\n  mldsa87.GenerateKey(nil)\n}\n",
                {"ML-DSA-65", "ML-DSA-87", "ML-KEM-768", "ML-KEM-1024"},
            ),
            (
                "a.js",
                "const { generateKeyPairSync } = require('node:crypto');\n"
                "generateKeyPairSync('ml-dsa-44');\ngenerateKeyPairSync('slh-dsa-shake-192f');\n"
                "generateKeyPairSync('ec', { namedCurve: 'P-256' });\n"
                "crypto.generateKeyPair('ml-kem-512', cb);\n"
                "crypto.subtle.generateKey({ name: 'ML-KEM-1024' }, true, ['encapsulateKey']);\n"
                "crypto.subtle.generateKey('ML-DSA-65', true, ['sign']);\n",
                {"ML-DSA-44", "ML-DSA-65", "SLH-DSA-SHAKE-192f", "EC", "ML-KEM-512", "ML-KEM-1024"},
            ),
            (
                "a.c",
                "void f(void) {\n"
                '  EVP_PKEY *a = EVP_PKEY_Q_keygen(NULL, NULL, "ML-KEM-768");\n'
                '  EVP_PKEY_CTX *b = EVP_PKEY_CTX_new_from_name(NULL, "ML-DSA-65", NULL);\n'
                "  EVP_PKEY_CTX *c = EVP_PKEY_CTX_new_id(EVP_PKEY_X25519, NULL);\n"
                "  EVP_PKEY_CTX *d = EVP_PKEY_CTX_new_id(EVP_PKEY_EC, NULL);\n}\n",
                {"ML-KEM-768", "ML-DSA-65", "X25519", "EC"},
            ),
        ],
    )
    def test_library_apis_are_detected(self, tmp_path: Path, filename: str, source: str, expected: set[str]) -> None:
        (tmp_path / filename).write_text(source, encoding="utf-8")
        inv = build_inventory(tmp_path)
        assert inv.coverage["files_with_errors"] == []
        assert {a.name for a in inv.assets} == expected
