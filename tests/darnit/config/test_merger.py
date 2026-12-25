"""Tests for config merging functionality.

This module tests merging a framework with operator configuration.
"""

import pytest
from pydantic import ValidationError

from darnit.config.control_loader import (
    control_from_effective,
    load_controls_from_effective,
    load_controls_from_framework,
)
from darnit.config.framework_schema import (
    ControlConfig,
    FrameworkConfig,
    FrameworkMetadata,
    HandlerInvocation,
    LocatorConfig,
    OnPassConfig,
)
from darnit.config.merger import (
    EffectiveConfig,
    EffectiveControl,
    load_framework_config,
    merge_configs,
    merge_control,
)


class TestMergeControl:
    """Test building a control's effective configuration."""

    def test_framework_only(self):
        """Test control built from its framework definition."""
        framework_control = ControlConfig(
            name="TestControl",
            level=1,
            domain="AC",
            description="Test description",
            tags={"category": "test"},
        )

        result = merge_control("TEST-01", framework_control)

        assert isinstance(result, EffectiveControl)
        assert result.name == "TestControl"
        assert result.level == 1
        assert result.domain == "AC"

    def test_level_and_domain_from_tags(self):
        """Test control built from framework definition declaring level and domain in tags."""
        framework_control = ControlConfig(
            name="TagControl",
            description="Control with level and domain in tags",
            tags={"level": 2, "domain": "QA", "security_severity": 7.5},
        )

        assert framework_control.level == 2
        assert framework_control.domain == "QA"
        assert framework_control.security_severity == 7.5

        result = merge_control("TEST-TAGS", framework_control)

        assert isinstance(result, EffectiveControl)
        assert result.level == 2
        assert result.domain == "QA"
        assert result.security_severity == 7.5
        assert result.tags["level"] == 2
        assert result.tags["domain"] == "QA"
        assert result.tags["security_severity"] == 7.5

    def test_level_conflict_with_tags_raises_error(self):
        """Declaring conflicting level between attribute and tags rejects loading."""
        with pytest.raises(ValidationError, match="Conflicting level declarations"):
            ControlConfig(
                name="ConflictLevel",
                description="desc",
                level=1,
                tags={"level": 2},
            )

    def test_domain_conflict_with_tags_raises_error(self):
        """Declaring conflicting domain between attribute and tags rejects loading."""
        with pytest.raises(ValidationError, match="Conflicting domain declarations"):
            ControlConfig(
                name="ConflictDomain",
                description="desc",
                domain="AC",
                tags={"domain": "QA"},
            )

    def test_security_severity_conflict_with_tags_raises_error(self):
        """Declaring conflicting security_severity rejects loading."""
        with pytest.raises(ValidationError, match="Conflicting security_severity declarations"):
            ControlConfig(
                name="ConflictSev",
                description="desc",
                security_severity=5.0,
                tags={"security_severity": 8.0},
            )

    def test_invalid_tags_level_type_raises_error(self):
        """Non-integer tags.level values (strings, floats, booleans) reject loading."""
        for invalid_level in ["L1", 1.5, True, False]:
            with pytest.raises(ValidationError, match="tags.level must be an integer"):
                ControlConfig(
                    name="InvalidLevel",
                    description="desc",
                    tags={"level": invalid_level},
                )

    def test_invalid_tags_domain_type_raises_error(self):
        """Non-string tags.domain values reject loading."""
        with pytest.raises(ValidationError, match="tags.domain must be a string"):
            ControlConfig(
                name="InvalidDomain",
                description="desc",
                tags={"domain": 123},
            )

    def test_invalid_tags_security_severity_type_raises_error(self):
        """Non-numeric or boolean tags.security_severity values reject loading."""
        for invalid_sev in ["high", True, False]:
            with pytest.raises(ValidationError, match="tags.security_severity must be a number"):
                ControlConfig(
                    name="InvalidSev",
                    description="desc",
                    tags={"security_severity": invalid_sev},
                )

    def test_invalid_level_type_raises_error(self):
        """Non-integer level values (strings, floats, booleans) reject loading."""
        for invalid_level in ["L1", 1.5, True, False]:
            with pytest.raises(ValidationError, match="level must be an integer"):
                ControlConfig(
                    name="InvalidLevel",
                    description="desc",
                    level=invalid_level,
                )

    def test_invalid_control_level_range_raises_error(self):
        """Control levels outside 1-3 (0, negative, >3) reject loading (fixes #701)."""
        for invalid_level in [0, -1, 4, 10]:
            with pytest.raises(ValidationError, match="Invalid control level"):
                ControlConfig(
                    name="InvalidRangeAttr",
                    description="desc",
                    level=invalid_level,
                )
            with pytest.raises(ValidationError, match="Invalid control level"):
                ControlConfig(
                    name="InvalidRangeTag",
                    description="desc",
                    tags={"level": invalid_level},
                )

    def test_valid_control_level_range_accepted(self):
        """Control levels 1, 2, and 3 are accepted as attributes and tags."""
        for valid_level in [1, 2, 3]:
            ctrl_attr = ControlConfig(name="ValidAttr", description="desc", level=valid_level)
            assert ctrl_attr.level == valid_level
            assert ctrl_attr.tags["level"] == valid_level

            ctrl_tag = ControlConfig(name="ValidTag", description="desc", tags={"level": valid_level})
            assert ctrl_tag.level == valid_level
            assert ctrl_tag.tags["level"] == valid_level

    def test_get_controls_by_level_with_tags_level(self):
        """get_controls_by_level returns controls whose level was declared in tags."""
        ctrl1 = ControlConfig(
            name="C1",
            description="desc",
            tags={"level": 1, "domain": "AC"},
        )
        ctrl2 = ControlConfig(
            name="C2",
            description="desc",
            level=2,
            domain="VM",
        )
        ctrl3 = ControlConfig(
            name="C3",
            description="desc",
        )

        fc = FrameworkConfig(
            metadata=FrameworkMetadata(name="test-fw", display_name="Test FW", version="0.1.0", description="desc"),
            controls={"C1": ctrl1, "C2": ctrl2, "C3": ctrl3},
        )

        l1_controls = fc.get_controls_by_level(1)
        assert "C1" in l1_controls
        assert "C2" not in l1_controls
        assert "C3" not in l1_controls

        l2_controls = fc.get_controls_by_level(2)
        assert "C2" in l2_controls
        assert "C1" not in l2_controls

        effective_cfg = merge_configs(fc)
        eff_l1 = effective_cfg.get_controls_by_level(1)
        assert "C1" in eff_l1
        eff_l2 = effective_cfg.get_controls_by_level(2)
        assert "C2" in eff_l2


class TestRemovedAdapterConfiguration:
    """The adapter keys removed in #487 (framework-design Appendix C)."""

    METADATA = '''[metadata]
name = "removed-adapters"
display_name = "Removed Adapters"
version = "0.1.0"
'''

    def test_control_check_key_fails_loading(self, tmp_path):
        path = tmp_path / "framework.toml"
        path.write_text(
            self.METADATA
            + '''
[controls."TEST-01"]
name = "TestControl"
description = "Test description"
check = { adapter = "kusari" }
'''
        )

        with pytest.raises(ValueError, match="control 'TEST-01' has unknown key 'check'"):
            load_framework_config(path)

    def test_adapter_tables_still_load_and_are_not_read(self, tmp_path):
        path = tmp_path / "framework.toml"
        path.write_text(
            self.METADATA
            + '''
[defaults]
check_adapter = "kusari"
remediation_adapter = "builtin"

[adapters.kusari]
type = "command"
command = "kusari"

[controls."TEST-01"]
name = "TestControl"
description = "Test description"
'''
        )

        effective = merge_configs(load_framework_config(path))

        assert list(effective.controls) == ["TEST-01"]
        assert not hasattr(effective, "adapters")
        assert not hasattr(effective.controls["TEST-01"], "check_adapter")


class TestMergeConfigs:
    """Test merging a framework with operator configuration."""

    def test_framework_only(self):
        """Test merging with no operator configuration."""
        framework = FrameworkConfig(
            metadata=FrameworkMetadata(
                name="test",
                display_name="Test Framework",
                version="1.0",
            ),
            controls={
                "TEST-01": ControlConfig(
                    name="Control1",
                    level=1,
                    domain="AC",
                    description="Test",
                ),
            },
        )

        result = merge_configs(framework)

        assert isinstance(result, EffectiveConfig)
        assert "TEST-01" in result.controls
        assert result.controls["TEST-01"].name == "Control1"


class TestEffectiveConfig:
    """Test EffectiveConfig behavior."""

    def test_get_controls_by_level(self):
        """Test filtering controls by level."""
        config = EffectiveConfig(
            framework_name="test",
            framework_version="1.0",
            controls={
                "L1-01": EffectiveControl(
                    control_id="L1-01",
                    name="L1",
                    level=1,
                    domain="AC",
                    description="Level 1",
                ),
                "L2-01": EffectiveControl(
                    control_id="L2-01",
                    name="L2",
                    level=2,
                    domain="BR",
                    description="Level 2",
                ),
                "L3-01": EffectiveControl(
                    control_id="L3-01",
                    name="L3",
                    level=3,
                    domain="QA",
                    description="Level 3",
                ),
            },
        )

        level1 = config.get_controls_by_level(1)
        level2 = config.get_controls_by_level(2)

        assert len(level1) == 1
        assert "L1-01" in level1
        assert len(level2) == 1
        assert "L2-01" in level2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestSieveGatingMetadataPreservation:
    """Regression tests for sieve gating metadata surviving the effective-config pipeline.

    The effective-config path (merge_control → control_from_effective) was silently
    dropping ``when``, ``depends_on``, ``inferred_from``, and ``on_pass`` from ALL
    controls, so every when-gate and inferred_from auto-pass was dead in production.
    These tests guard against that regression.
    """

    def _make_framework_control_with_gating(self) -> ControlConfig:
        """Build a FrameworkControl carrying all four gating metadata fields."""
        return ControlConfig(
            name="GatedControl",
            level=1,
            domain="QA",
            description="A control with all sieve gating fields set",
            when={"has_releases": True},
            depends_on=["OSPS-AC-01.01"],
            inferred_from="OSPS-AC-02.01",
            on_pass=OnPassConfig(project_update={"security.policy.path": "$EVIDENCE.relative_path"}),
        )

    def test_merge_control_preserves_gating_metadata(self):
        """All four gating fields must survive merge_control into EffectiveControl."""
        framework_control = self._make_framework_control_with_gating()

        effective = merge_control("OSPS-QA-02.01", framework_control)

        assert effective.when == {"has_releases": True}, (
            "merge_control dropped 'when' — when-gates will be silently ignored"
        )
        assert effective.depends_on == ["OSPS-AC-01.01"], (
            "merge_control dropped 'depends_on' — control ordering will be wrong"
        )
        assert effective.inferred_from == "OSPS-AC-02.01", (
            "merge_control dropped 'inferred_from' — auto-pass will never trigger"
        )
        assert effective.on_pass is not None, (
            "merge_control dropped 'on_pass' — project context will not be updated on pass"
        )
        assert effective.on_pass.get("project_update", {}).get("security.policy.path") == "$EVIDENCE.relative_path"

    def test_control_from_effective_preserves_gating_metadata(self):
        """All four gating fields must survive control_from_effective into ControlSpec.metadata."""
        framework_control = self._make_framework_control_with_gating()

        effective = merge_control("OSPS-QA-02.01", framework_control)
        spec = control_from_effective("OSPS-QA-02.01", effective)

        assert "when" in spec.metadata, (
            "control_from_effective dropped 'when' from ControlSpec.metadata"
        )
        assert spec.metadata["when"] == {"has_releases": True}

        assert "depends_on" in spec.metadata, (
            "control_from_effective dropped 'depends_on' from ControlSpec.metadata"
        )
        assert spec.metadata["depends_on"] == ["OSPS-AC-01.01"]

        assert "inferred_from" in spec.metadata, (
            "control_from_effective dropped 'inferred_from' from ControlSpec.metadata"
        )
        assert spec.metadata["inferred_from"] == "OSPS-AC-02.01"

        assert "on_pass" in spec.metadata, (
            "control_from_effective dropped 'on_pass' from ControlSpec.metadata"
        )
        assert spec.metadata["on_pass"].get("project_update", {}).get("security.policy.path") == "$EVIDENCE.relative_path"

    def test_control_without_gating_metadata_is_unaffected(self):
        """Controls without optional gating fields must continue to work normally."""
        framework_control = ControlConfig(
            name="PlainControl",
            level=2,
            domain="BR",
            description="A control with no optional gating fields",
        )

        effective = merge_control("OSPS-BR-01.01", framework_control)
        spec = control_from_effective("OSPS-BR-01.01", effective)

        # Optional fields default to None — must not appear in metadata
        assert effective.when is None
        assert effective.depends_on is None
        assert effective.inferred_from is None
        assert effective.on_pass is None
        assert "when" not in spec.metadata
        assert "depends_on" not in spec.metadata
        assert "inferred_from" not in spec.metadata
        assert "on_pass" not in spec.metadata


class TestAutoDerivedOnPassEffectiveConfig:
    """Effective-config loading must derive on_pass exactly like direct loading (spec 11.2)."""

    @staticmethod
    def _framework(
        *,
        on_pass=None,
        passes=None,
        locator=None,
    ) -> FrameworkConfig:
        return FrameworkConfig(
            metadata=FrameworkMetadata(name="test-fw", display_name="Test FW", version="1.0.0", description="desc"),
            controls={
                "TEST-DO-01.01": ControlConfig(
                    name="ReadmeExists",
                    level=1,
                    domain="DO",
                    description="A README exists",
                    passes=passes,
                    locator=locator,
                    on_pass=on_pass,
                )
            },
        )

    @staticmethod
    def _project_update(spec) -> dict:
        on_pass = spec.metadata.get("on_pass")
        assert on_pass is not None
        if hasattr(on_pass, "project_update"):
            return on_pass.project_update
        return on_pass["project_update"]

    def test_effective_and_direct_loading_derive_same_on_pass(self):
        framework = self._framework(
            passes=[HandlerInvocation(handler="file_exists", use_locator=True)],
            locator=LocatorConfig(project_path="documentation.readme", discover=["README.md"]),
        )

        direct = load_controls_from_framework(framework)
        effective = load_controls_from_effective(merge_configs(framework))

        assert len(direct) == len(effective) == 1
        expected = {"documentation.readme": "$EVIDENCE.relative_path"}
        assert self._project_update(direct[0]) == expected
        assert self._project_update(effective[0]) == expected

    def test_explicit_on_pass_takes_precedence_in_effective_config(self):
        framework = self._framework(
            passes=[HandlerInvocation(handler="file_exists", use_locator=True)],
            locator=LocatorConfig(project_path="documentation.readme", discover=["README.md"]),
            on_pass=OnPassConfig(project_update={"custom": "value"}),
        )

        effective = merge_configs(framework).controls["TEST-DO-01.01"]

        assert effective.on_pass == {"project_update": {"custom": "value"}}

    def test_no_derived_on_pass_without_file_exists_handler(self):
        framework = self._framework(
            passes=[HandlerInvocation(handler="manual", steps=["Verify manually"])],
            locator=LocatorConfig(project_path="documentation.readme", discover=["README.md"]),
        )

        assert merge_control("TEST-DO-01.01", framework.controls["TEST-DO-01.01"]).on_pass is None
        assert merge_configs(framework).controls["TEST-DO-01.01"].on_pass is None

    def test_no_derived_on_pass_without_locator_project_path(self):
        framework = self._framework(
            passes=[HandlerInvocation(handler="file_exists", use_locator=True)],
            locator=LocatorConfig(discover=["README.md"]),
        )

        assert merge_control("TEST-DO-01.01", framework.controls["TEST-DO-01.01"]).on_pass is None
        assert merge_configs(framework).controls["TEST-DO-01.01"].on_pass is None

    def test_custom_control_auto_derives_on_pass(self):
        from darnit.config.operator.schema import OperatorConfig

        control = ControlConfig(
            name="CustomReadme",
            description="Custom README check",
            passes=[HandlerInvocation(handler="file_exists", use_locator=True)],
            locator=LocatorConfig(project_path="documentation.readme", discover=["README.md"]),
        )
        framework = FrameworkConfig(
            metadata=FrameworkMetadata(name="test-fw", display_name="Test FW", version="1.0.0", description="desc"),
        )
        operator = OperatorConfig(schema_version=1, custom_controls={"CUSTOM-01": control})

        effective = merge_configs(framework, operator).controls["CUSTOM-01"]

        assert effective.on_pass == {"project_update": {"documentation.readme": "$EVIDENCE.relative_path"}}


class TestLoadFrameworkConfig:
    def test_load_framework_config_success(self, tmp_path):
        config_path = tmp_path / "valid.toml"
        template_file = tmp_path / "template.md"
        template_file.write_text("Hello $OWNER")

        config_path.write_text("""[metadata]
name = "test"
version = "1.0"
display_name = "test"
[templates.test_template]
file = "template.md"
""")

        config = load_framework_config(config_path)
        assert "test_template" in config.templates
        assert config.templates["test_template"].file == "template.md"

    def test_load_framework_config_missing_template(self, tmp_path):
        config_path = tmp_path / "invalid.toml"

        config_path.write_text("""[metadata]
name = "test"
version = "1.0"
display_name = "test"
[templates.test_template]
file = "missing.md"
""")

        with pytest.raises(FileNotFoundError, match="not found relative to framework config"):
            load_framework_config(config_path)
