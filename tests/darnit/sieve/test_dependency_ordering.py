"""Regression tests for dependency-aware control ordering and cycle detection."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from darnit.cli import main
from darnit.config.control_loader import load_controls_from_effective, load_controls_from_framework
from darnit.config.framework_schema import (
    ControlConfig,
    FrameworkConfig,
    FrameworkMetadata,
    HandlerInvocation,
)
from darnit.config.merger import (
    load_effective_config_by_name,
    load_framework_config,
    merge_configs,
    validate_framework_config,
)
from darnit.config.operator.loader import LoadedOperatorConfig
from darnit.config.operator.schema import OperatorConfig
from darnit.server.tools.builtin_audit import builtin_audit
from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
    get_sieve_handler_registry,
    reset_sieve_handler_registry,
)
from darnit.sieve.models import ControlSpec
from darnit.sieve.orchestrator import SieveOrchestrator
from darnit.tools.audit import run_sieve_audit


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_sieve_handler_registry()
    yield
    reset_sieve_handler_registry()


def _spec(
    control_id: str,
    *,
    level: int | None = 1,
    domain: str = "TEST",
    depends_on: list[str] | None = None,
    inferred_from: str | None = None,
    passes: list[HandlerInvocation] | None = None,
) -> ControlSpec:
    metadata: dict[str, object] = {}
    if depends_on is not None:
        metadata["depends_on"] = depends_on
    if inferred_from is not None:
        metadata["inferred_from"] = inferred_from
    if passes is not None:
        metadata["handler_invocations"] = passes
    return ControlSpec(
        control_id=control_id,
        level=level,
        domain=domain,
        name=f"Control {control_id}",
        description=f"Test control {control_id}",
        metadata=metadata,
    )


def _loaded_operator(config: OperatorConfig | None = None) -> LoadedOperatorConfig:
    return LoadedOperatorConfig(
        config=config or OperatorConfig(schema_version=1),
        source="test",
        digest="0" * 64,
        permission_check="ok",
    )


class TestDependencyOrderingExecution:
    @pytest.mark.unit
    def test_reverse_alphabetical_inferred_from_via_builtin_audit(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")

        fw_toml = tmp_path / "demo.toml"
        fw_toml.write_text(
            """
[metadata]
name = "demo"
display_name = "Demo"
version = "0.1.0"

[controls."Z-01"]
name = "ReadmeExists"
description = "README exists"
tags = { level = 1, domain = "DOC" }

[[controls."Z-01".passes]]
handler = "file_exists"
files = ["README.md"]
existence = true

[controls."A-01"]
name = "InferredControl"
description = "Auto-passes when Z-01 passes"
inferred_from = "Z-01"
tags = { level = 1, domain = "DOC" }

[[controls."A-01".passes]]
handler = "manual"
steps = ["Verify manually"]
""".strip(),
            encoding="utf-8",
        )

        framework = load_framework_config(fw_toml)
        with (
            patch("darnit.config.merger.resolve_framework_path", return_value=fw_toml),
            patch("darnit.tools.audit._get_framework_config_path", return_value=fw_toml),
            patch("darnit.tools.audit._load_framework", return_value=framework),
            patch("darnit.core.discovery.get_implementation", return_value=None),
        ):
            payload = json.loads(
                asyncio.run(
                    builtin_audit(
                        local_path=str(repo),
                        output_format="json",
                        owner="o",
                        repo="r",
                        _framework_name="demo",
                    )
                )
            )

        by_id = {entry["id"]: entry for entry in payload["results"]}
        assert by_id["Z-01"]["status"] == "PASS"
        assert by_id["A-01"]["status"] == "PASS"
        assert by_id["A-01"]["concluded_by"] == "inferred_from"

    @pytest.mark.unit
    def test_reverse_order_depends_on_exposes_dependency_status(self, tmp_path: Path) -> None:
        seen_evidence: dict[str, str | None] = {}
        seen_ctx_deps: dict[str, str | None] = {}
        execution_order: list[str] = []

        def read_dep(_cfg: dict, ctx: HandlerContext) -> HandlerResult:
            execution_order.append(ctx.control_id)
            seen_evidence[ctx.control_id] = ctx.gathered_evidence.get("dependency.ZZZ-BASE.status")
            seen_ctx_deps[ctx.control_id] = ctx.dependency_results.get("ZZZ-BASE")
            return HandlerResult(status=HandlerResultStatus.PASS, message="ok")

        def base_pass(_cfg: dict, ctx: HandlerContext) -> HandlerResult:
            execution_order.append(ctx.control_id)
            return HandlerResult(status=HandlerResultStatus.PASS, message="base ok")

        registry = get_sieve_handler_registry()
        registry.register("dep_reader", phase="deterministic", handler_fn=read_dep, ceiling={"pass", "fail"})
        registry.register("base_pass", phase="deterministic", handler_fn=base_pass, ceiling={"pass", "fail"})

        controls = [
            _spec("AAA-DEP", depends_on=["ZZZ-BASE"], passes=[HandlerInvocation(handler="dep_reader")]),
            _spec("ZZZ-BASE", passes=[HandlerInvocation(handler="base_pass")]),
        ]

        results, _ = run_sieve_audit(
            "o",
            "r",
            str(tmp_path),
            "main",
            controls=controls,
            evaluate_claims=False,
            write_cache=False,
        )

        assert execution_order == ["ZZZ-BASE", "AAA-DEP"]
        assert [r["id"] for r in results] == ["ZZZ-BASE", "AAA-DEP"]
        assert seen_evidence["AAA-DEP"] == "PASS"
        assert seen_ctx_deps["AAA-DEP"] == "PASS"

    @pytest.mark.unit
    def test_three_control_transitive_dependency_chain(self, tmp_path: Path) -> None:
        observed: dict[str, str | None] = {}

        def check_leaf(_cfg: dict, ctx: HandlerContext) -> HandlerResult:
            observed["mid_status"] = ctx.gathered_evidence.get("dependency.M-MID.status")
            return HandlerResult(status=HandlerResultStatus.PASS, message="leaf ok")

        registry = get_sieve_handler_registry()
        registry.register("check_leaf", phase="deterministic", handler_fn=check_leaf, ceiling={"pass", "fail"})

        (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
        controls = [
            _spec("A-LEAF", depends_on=["M-MID"], passes=[HandlerInvocation(handler="check_leaf")]),
            _spec("M-MID", inferred_from="Z-ROOT", passes=[HandlerInvocation(handler="manual", steps=["Check"])]),
            _spec("Z-ROOT", passes=[HandlerInvocation(handler="file_exists", files=["README.md"], existence=True)]),
        ]

        results, _ = run_sieve_audit(
            "o",
            "r",
            str(tmp_path),
            "main",
            controls=controls,
            evaluate_claims=False,
            write_cache=False,
        )

        assert [r["id"] for r in results] == ["Z-ROOT", "M-MID", "A-LEAF"]
        by_id = {r["id"]: r for r in results}
        assert by_id["Z-ROOT"]["status"] == "PASS"
        assert by_id["M-MID"]["status"] == "PASS"
        assert by_id["M-MID"]["concluded_by"] == "inferred_from"
        assert by_id["A-LEAF"]["status"] == "PASS"
        assert observed["mid_status"] == "PASS"

    @pytest.mark.unit
    def test_ready_controls_tie_break_by_original_index(self) -> None:
        from darnit.sieve.models import order_controls_topologically

        # D-1, B-1, Z-1, A-1 are initially ready and keep their declaration order;
        # C-1 must wait for Z-1, then beats ready A-1 because index(C-1)=0 < index(A-1)=4.
        controls = [
            _spec("C-1", depends_on=["Z-1"]),
            _spec("D-1"),
            _spec("B-1"),
            _spec("Z-1"),
            _spec("A-1"),
        ]
        ordered = order_controls_topologically(controls)
        assert [c.control_id for c in ordered] == ["D-1", "B-1", "Z-1", "C-1", "A-1"]

        # Independent ready controls with an earlier-ready branch and later-ready pair.
        independent_only = [_spec("D-1"), _spec("B-1"), _spec("A-1")]
        assert [c.control_id for c in order_controls_topologically(independent_only)] == [
            "D-1",
            "B-1",
            "A-1",
        ]

    @pytest.mark.unit
    def test_malformed_bare_string_depends_on_is_ignored(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        from darnit.sieve.models import order_controls_topologically

        # If "Z-01" were iterated character-by-character, A-01 would be delayed
        # until after controls named "Z", "0", and "1".
        bad_spec = ControlSpec(
            control_id="A-01",
            level=1,
            domain="TEST",
            name="Malformed",
            description="Bare string depends_on",
            metadata={"depends_on": "Z-01"},
        )
        controls = [bad_spec, _spec("Z"), _spec("0"), _spec("1")]

        with caplog.at_level(logging.WARNING):
            ordered = order_controls_topologically(controls)

        assert [c.control_id for c in ordered] == ["A-01", "Z", "0", "1"]
        assert "ignoring malformed depends_on metadata" in caplog.text

    @pytest.mark.unit
    def test_duplicate_control_ids_raise_value_error(self) -> None:
        from darnit.sieve.models import order_controls_topologically

        controls = [_spec("DUP-01"), _spec("OTHER-01"), _spec("DUP-01")]
        with pytest.raises(ValueError, match=r"Duplicate control_id.*DUP-01"):
            order_controls_topologically(controls)

    @pytest.mark.unit
    def test_unknown_dependency_remains_non_fatal(self, tmp_path: Path) -> None:
        cfg = FrameworkConfig(
            metadata=FrameworkMetadata(name="unknown-dep", display_name="Unknown Dep", version="0.1.0"),
            controls={
                "C-01": ControlConfig(
                    name="DependsUnknown",
                    level=1,
                    domain="TEST",
                    description="Depends on missing control",
                    depends_on=["MISSING-99"],
                    passes=[HandlerInvocation(handler="manual", steps=["Check"])],
                ),
                "C-02": ControlConfig(
                    name="InferredUnknown",
                    level=1,
                    domain="TEST",
                    description="Inferred from missing control",
                    inferred_from="MISSING-88",
                    passes=[HandlerInvocation(handler="manual", steps=["Check"])],
                ),
            },
        )

        specs = load_controls_from_framework(cfg)
        assert [s.control_id for s in specs] == ["C-01", "C-02"]

        effective_specs = load_controls_from_effective(merge_configs(cfg))
        assert [s.control_id for s in effective_specs] == ["C-01", "C-02"]

        results, _ = run_sieve_audit(
            "o",
            "r",
            str(tmp_path),
            "main",
            controls=specs,
            evaluate_claims=False,
            write_cache=False,
        )
        assert [r["id"] for r in results] == ["C-01", "C-02"]

    @pytest.mark.unit
    def test_filtered_out_dependencies_are_not_pulled_into_results(self, tmp_path: Path) -> None:
        (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
        controls = [
            _spec(
                "L2-DEP",
                level=2,
                depends_on=["L1-BASE"],
                inferred_from="L1-BASE",
                passes=[HandlerInvocation(handler="manual", steps=["Check"])],
            ),
            _spec(
                "L1-BASE",
                level=1,
                passes=[HandlerInvocation(handler="file_exists", files=["README.md"], existence=True)],
            ),
        ]

        by_tags, _ = run_sieve_audit(
            "o",
            "r",
            str(tmp_path),
            "main",
            controls=controls,
            tags=["level=2"],
            evaluate_claims=False,
            write_cache=False,
        )
        assert [r["id"] for r in by_tags] == ["L2-DEP"]

        by_ids, _ = run_sieve_audit(
            "o",
            "r",
            str(tmp_path),
            "main",
            controls=controls,
            control_ids=["L2-DEP"],
            evaluate_claims=False,
            write_cache=False,
        )
        assert [r["id"] for r in by_ids] == ["L2-DEP"]

    @pytest.mark.unit
    def test_openssf_baseline_vm_dependency_order_in_builtin_audit(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "SECURITY.md").write_text("# Security\n", encoding="utf-8")

        effective = load_effective_config_by_name("openssf-baseline")
        loaded_ids = [c.control_id for c in load_controls_from_effective(effective)]
        assert loaded_ids.index("OSPS-VM-02.01") < loaded_ids.index("OSPS-VM-01.01")

        seen_order: list[str] = []
        original_verify = SieveOrchestrator.verify

        def spy_verify(self: SieveOrchestrator, control_spec: ControlSpec, context):
            seen_order.append(control_spec.control_id)
            return original_verify(self, control_spec, context)

        with patch.object(SieveOrchestrator, "verify", spy_verify):
            payload = json.loads(
                asyncio.run(
                    builtin_audit(
                        local_path=str(repo),
                        level=2,
                        output_format="json",
                        tags="domain=VM",
                        owner="o",
                        repo="r",
                        _framework_name="openssf-baseline",
                    )
                )
            )

        assert seen_order.index("OSPS-VM-02.01") < seen_order.index("OSPS-VM-01.01")
        result_ids = [r["id"] for r in payload["results"]]
        assert result_ids.index("OSPS-VM-02.01") < result_ids.index("OSPS-VM-01.01")

    @pytest.mark.unit
    def test_composition_and_operator_custom_control_dependencies(self, tmp_path: Path) -> None:
        source_toml = tmp_path / "source.toml"
        source_toml.write_text(
            """
[metadata]
name = "src-fw"
display_name = "Source"
version = "0.1.0"

[controls."SRC-01"]
name = "SourceReadme"
description = "README exists"
tags = { level = 1, domain = "DOC" }

[[controls."SRC-01".passes]]
handler = "file_exists"
files = ["README.md"]
existence = true
""".strip(),
            encoding="utf-8",
        )

        # Inline control ("A-INLINE") is seeded before composed control ("SRC-01").
        composite_toml = tmp_path / "composite.toml"
        composite_toml.write_text(
            """
[metadata]
name = "comp-fw"
display_name = "Composite"
version = "0.1.0"

[[compose]]
source = "src-fw"
include_controls = ["SRC-01"]

[controls."A-INLINE"]
name = "InlineDependent"
description = "Inferred from composed SRC-01"
inferred_from = "SRC-01"
tags = { level = 1, domain = "DOC" }

[[controls."A-INLINE".passes]]
handler = "manual"
steps = ["Check"]
""".strip(),
            encoding="utf-8",
        )

        source_cfg = load_framework_config(source_toml)
        with patch("darnit.core.composition._default_source_loader", return_value=source_cfg):
            composite_cfg = load_framework_config(composite_toml)

        # Operator adds custom control OP-01, and overrides A-INLINE? Instead add
        # operator custom control OP-00 that passes, and OP-01? Even better:
        # OP-02 depends on OP-03 appended in reverse order in operator custom_controls.
        operator = OperatorConfig(
            schema_version=1,
            custom_controls={
                "OP-01": ControlConfig(
                    name="OpDependent",
                    level=1,
                    domain="OP",
                    description="Inferred from OP-02",
                    inferred_from="OP-02",
                    passes=[HandlerInvocation(handler="manual", steps=["Check"])],
                ),
                "OP-02": ControlConfig(
                    name="OpBase",
                    level=1,
                    domain="OP",
                    description="Checks LICENSE",
                    passes=[HandlerInvocation(handler="file_exists", files=["LICENSE"], existence=True)],
                ),
            },
        )

        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        (repo / "LICENSE").write_text("MIT\n", encoding="utf-8")

        loaded_op = _loaded_operator(operator)
        with (
            patch("darnit.tools.audit._get_framework_config_path", return_value=composite_toml),
            patch("darnit.tools.audit._load_framework", return_value=composite_cfg),
            patch("darnit.core.discovery.register_implementation_handlers", return_value=False),
        ):
            results, _ = run_sieve_audit(
                "o",
                "r",
                str(repo),
                "main",
                framework_name="comp-fw",
                operator_config=loaded_op,
                evaluate_claims=False,
                write_cache=False,
            )

        ids = [r["id"] for r in results]
        assert ids.index("SRC-01") < ids.index("A-INLINE")
        assert ids.index("OP-02") < ids.index("OP-01")
        by_id = {r["id"]: r for r in results}
        assert by_id["A-INLINE"]["status"] == "PASS"
        assert by_id["A-INLINE"]["concluded_by"] == "inferred_from"
        assert by_id["OP-01"]["status"] == "PASS"
        assert by_id["OP-01"]["concluded_by"] == "inferred_from"


class TestDependencyCycleDetection:
    @pytest.mark.unit
    @pytest.mark.parametrize("field", ["depends_on", "inferred_from"])
    def test_self_dependency_rejected(self, field: str, tmp_path: Path) -> None:
        from darnit.sieve.models import ControlDependencyCycleError

        dep_kw = {"depends_on": ["SELF-01"]} if field == "depends_on" else {"inferred_from": "SELF-01"}
        cfg = FrameworkConfig(
            metadata=FrameworkMetadata(name="self-cycle", display_name="Self Cycle", version="0.1.0"),
            controls={
                "SELF-01": ControlConfig(
                    name="SelfCycle",
                    level=1,
                    domain="TEST",
                    description="Depends on itself",
                    **dep_kw,
                )
            },
        )

        with pytest.raises(ControlDependencyCycleError, match="SELF-01"):
            load_controls_from_framework(cfg)
        with pytest.raises(ControlDependencyCycleError, match="SELF-01"):
            load_controls_from_effective(merge_configs(cfg))
        with pytest.raises(ControlDependencyCycleError, match="SELF-01"):
            run_sieve_audit(
                "o",
                "r",
                str(tmp_path),
                "main",
                controls=[_spec("SELF-01", **dep_kw)],
                evaluate_claims=False,
                write_cache=False,
            )

    @pytest.mark.unit
    def test_two_node_cycle_rejected(self, tmp_path: Path) -> None:
        from darnit.sieve.models import ControlDependencyCycleError

        cfg = FrameworkConfig(
            metadata=FrameworkMetadata(name="two-cycle", display_name="Two Cycle", version="0.1.0"),
            controls={
                "A-01": ControlConfig(
                    name="A",
                    level=1,
                    domain="TEST",
                    description="A",
                    inferred_from="B-01",
                ),
                "B-01": ControlConfig(
                    name="B",
                    level=1,
                    domain="TEST",
                    description="B",
                    depends_on=["A-01"],
                ),
            },
        )

        with pytest.raises(ControlDependencyCycleError, match="A-01.*B-01"):
            load_controls_from_framework(cfg)
        with pytest.raises(ControlDependencyCycleError, match="A-01.*B-01"):
            load_controls_from_effective(merge_configs(cfg))
        with pytest.raises(ControlDependencyCycleError, match="A-01.*B-01"):
            run_sieve_audit(
                "o",
                "r",
                str(tmp_path),
                "main",
                controls=[_spec("A-01", inferred_from="B-01"), _spec("B-01", depends_on=["A-01"])],
                evaluate_claims=False,
                write_cache=False,
            )

    @pytest.mark.unit
    def test_longer_cycle_rejected(self, tmp_path: Path) -> None:
        from darnit.sieve.models import ControlDependencyCycleError

        specs = [
            _spec("N-01", depends_on=["N-02"]),
            _spec("N-02", inferred_from="N-03"),
            _spec("N-03", depends_on=["N-01"]),
            _spec("IND-01"),
        ]

        with pytest.raises(ControlDependencyCycleError) as exc_info:
            run_sieve_audit(
                "o",
                "r",
                str(tmp_path),
                "main",
                controls=specs,
                evaluate_claims=False,
                write_cache=False,
            )

        msg = str(exc_info.value)
        assert "N-01" in msg
        assert "N-02" in msg
        assert "N-03" in msg
        assert "IND-01" not in msg

    @pytest.mark.unit
    def test_validate_command_rejects_dependency_cycle(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        toml_path = tmp_path / "cycle.toml"
        toml_path.write_text(
            """
[metadata]
name = "cycle-fw"
display_name = "Cycle Framework"
version = "0.1.0"

[controls."A-01"]
name = "ControlA"
description = "Depends on B-01"
inferred_from = "B-01"

[controls."B-01"]
name = "ControlB"
description = "Depends on A-01"
depends_on = ["A-01"]
""".strip(),
            encoding="utf-8",
        )

        config = load_framework_config(toml_path)
        errors = validate_framework_config(config)
        assert len(errors) == 1
        assert "Control dependency cycle detected:" in errors[0]
        assert "A-01 -> B-01 -> A-01" in errors[0]

        caplog.clear()
        with caplog.at_level(logging.ERROR):
            exit_code = main(["validate", str(toml_path)])

        assert exit_code == 1
        assert "A-01 -> B-01 -> A-01" in caplog.text

    @pytest.mark.unit
    def test_validate_command_allows_valid_deps_and_warns_unknown_ref(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        toml_path = tmp_path / "valid_with_unknown_dep.toml"
        toml_path.write_text(
            """
[metadata]
name = "valid-deps"
display_name = "Valid Deps"
version = "0.1.0"

[controls."C-01"]
name = "FirstDeclared"
description = "Depends on C-02 and missing control"
depends_on = ["C-02", "MISSING-99"]

[[controls."C-01".passes]]
handler = "uninstalled-plugin-handler"

[controls."C-02"]
name = "SecondDeclared"
description = "Base control"
""".strip(),
            encoding="utf-8",
        )

        with caplog.at_level(logging.WARNING):
            exit_code = main(["validate", str(toml_path)])

        assert exit_code == 0
        assert "MISSING-99" in caplog.text

    @pytest.mark.unit
    def test_leading_node_into_cycle_excluded_from_cycle_trace(self) -> None:
        from darnit.sieve.models import ControlDependencyCycleError, order_controls_topologically

        # LEAD-01 comes first (min remaining index), feeds into CYC-A <-> CYC-B,
        # and must be trimmed by path[cycle_start:] from the reported cycle.
        specs = [
            _spec("LEAD-01", depends_on=["CYC-A"]),
            _spec("CYC-A", depends_on=["CYC-B"]),
            _spec("CYC-B", inferred_from="CYC-A"),
        ]
        with pytest.raises(ControlDependencyCycleError) as exc_info:
            order_controls_topologically(specs)

        assert exc_info.value.cycle == ["CYC-A", "CYC-B", "CYC-A"]
        assert "LEAD-01" not in str(exc_info.value)

    @pytest.mark.unit
    def test_operator_custom_control_cycle_rejected(self, tmp_path: Path) -> None:
        from darnit.sieve.models import ControlDependencyCycleError

        fw_toml = tmp_path / "fw.toml"
        fw_toml.write_text(
            """
[metadata]
name = "op-cycle-fw"
display_name = "Op Cycle"
version = "0.1.0"

[controls."FW-01"]
name = "FrameworkControl"
description = "Depends on operator custom control OP-01"
depends_on = ["OP-01"]
tags = { level = 1, domain = "TEST" }

[[controls."FW-01".passes]]
handler = "manual"
steps = ["Check"]
""".strip(),
            encoding="utf-8",
        )
        fw_cfg = load_framework_config(fw_toml)

        operator = OperatorConfig(
            schema_version=1,
            custom_controls={
                "OP-01": ControlConfig(
                    name="OpControl",
                    level=1,
                    domain="OP",
                    description="Inferred from FW-01 creating a cross-config cycle",
                    inferred_from="FW-01",
                    passes=[HandlerInvocation(handler="manual", steps=["Check"])],
                )
            },
        )
        loaded_op = _loaded_operator(operator)

        with (
            patch("darnit.tools.audit._get_framework_config_path", return_value=fw_toml),
            patch("darnit.tools.audit._load_framework", return_value=fw_cfg),
            patch("darnit.core.discovery.register_implementation_handlers", return_value=False),
            pytest.raises(ControlDependencyCycleError, match="FW-01.*OP-01|OP-01.*FW-01"),
        ):
            run_sieve_audit(
                "o",
                "r",
                str(tmp_path),
                "main",
                framework_name="op-cycle-fw",
                operator_config=loaded_op,
                evaluate_claims=False,
                write_cache=False,
            )

    @pytest.mark.unit
    def test_cli_audit_and_plan_reject_dependency_cycle(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()

        fw_dir = tmp_path / "fw"
        fw_dir.mkdir()
        cycle_toml = fw_dir / "cycle.toml"
        cycle_toml.write_text(
            """
[metadata]
name = "cli-cycle"
display_name = "CLI Cycle"
version = "0.1.0"

[audit_profiles.quick]
controls = ["A-01"]

[controls."A-01"]
name = "ControlA"
description = "Inferred from B-01"
inferred_from = "B-01"

[[controls."A-01".passes]]
handler = "manual"
steps = ["Check A"]

[controls."B-01"]
name = "ControlB"
description = "Depends on A-01"
depends_on = ["A-01"]

[[controls."B-01".passes]]
handler = "manual"
steps = ["Check B"]
""".strip(),
            encoding="utf-8",
        )

        with caplog.at_level(logging.ERROR):
            audit_exit = main(["audit", "-f", str(cycle_toml), str(repo)])
        assert audit_exit == 1
        assert "Control dependency cycle detected:" in caplog.text
        assert "A-01 -> B-01 -> A-01" in caplog.text

        caplog.clear()
        with caplog.at_level(logging.ERROR):
            plan_exit = main(["plan", "-f", str(cycle_toml), str(repo)])
        assert plan_exit == 1
        assert "A-01 -> B-01 -> A-01" in caplog.text

        caplog.clear()
        with caplog.at_level(logging.ERROR):
            plan_profile_exit = main(["plan", "-f", str(cycle_toml), "--profile", "quick", str(repo)])
        assert plan_profile_exit == 1
        assert "A-01 -> B-01 -> A-01" in caplog.text
