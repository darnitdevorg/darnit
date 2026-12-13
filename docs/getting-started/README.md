# Getting Started with Darnit Development

Welcome to the darnit contributor documentation. Choose your path below based on what you want to work on.

## Choose Your Path

### I want to use darnit with Claude Code

Use skills for guided compliance workflows — no need to call individual tools.

1. [Using Skills](using-skills.md) — Install, usage examples, profiles, multi-module support

### I want to work on the framework

The core darnit framework — plugin system, sieve pipeline, configuration, MCP server.

1. [Environment Setup](environment-setup.md) — Prerequisites, fork, clone, install
2. [Framework Development](framework-development.md) — Architecture, separation rules, sieve pipeline (with diagrams)
3. [Testing Guide](testing.md) — Running and writing tests
4. [Development Workflow](development-workflow.md) — Pre-commit checklist, branching, PRs

### I want to create or modify an implementation

Compliance framework plugins — TOML controls, CEL expressions, remediation, custom handlers.

1. [Environment Setup](environment-setup.md) — Prerequisites, fork, clone, install
2. [Implementation Development](implementation-development.md) — TOML controls, pass types, handlers, entry points
3. [How a Control's Result Is Concluded](../plugin-authoring/control-conclusions.md) — Outcomes, ceilings, promotions, empty scans, `when`-based `N/A`, artifact tools
4. [CEL Reference](cel-reference.md) — CEL expression syntax and common pitfalls
5. [Testing Guide](testing.md) — Running and writing tests
6. [Development Workflow](development-workflow.md) — Pre-commit checklist, branching, PRs

**Tutorials** (complete copy-paste walkthroughs):
- [Add a New Control](../tutorials/add-new-control.md) — Add a control to the OpenSSF Baseline
- [Create a New Implementation](../tutorials/create-new-implementation.md) — Build a plugin from scratch

### I want to assemble an org-specific posture from existing implementations

Composition — TOML-only mix of slices from already-installed implementations ("OpenSSF Baseline L1+L2 + three named SLSA controls + our internal controls"). No Python composition code; upstream sources stay upgrade-current.

1. [Environment Setup](environment-setup.md) — Prerequisites, fork, clone, install
2. [Composition Quickstart](../../specs/013-plugin-composition/quickstart.md) — End-to-end walkthrough for an `acme-baseline` composite
3. [TOML schema contract](../../specs/013-plugin-composition/contracts/toml-schema.md) — `[[compose]]`, `[overrides."ID"]`, `allow_conflicts` semantics
4. [Implementation Guide §12](../IMPLEMENTATION_GUIDE.md#12-composition-assembling-implementations-from-other-implementations) — When to compose vs fork, conflict-resolution escape hatches, provenance contract

## Quick Reference

| Guide | What it covers |
|-------|---------------|
| [Environment Setup](environment-setup.md) | Prerequisites, fork/clone, install, verify |
| [Framework Development](framework-development.md) | Package structure, separation rules, sieve pipeline, Mermaid diagrams |
| [Implementation Development](implementation-development.md) | TOML controls, pass types, handlers, entry points, MCP tools |
| [Control Conclusions](../plugin-authoring/control-conclusions.md) | Handler outcomes, ceilings, `promotion`, empty scans, `when`-based `N/A`, artifact tools |
| [CEL Reference](cel-reference.md) | CEL syntax, context variables, escaping rules, pitfalls |
| [Testing Guide](testing.md) | Running tests, test structure, writing new tests |
| [Development Workflow](development-workflow.md) | Pre-commit checklist, branching, commits, PRs |
| [Troubleshooting](troubleshooting.md) | Common issues and solutions |

## Having Issues?

Check the [Troubleshooting Guide](troubleshooting.md) first. If that doesn't help, [open an issue](https://github.com/darnitdevorg/darnit/issues).
