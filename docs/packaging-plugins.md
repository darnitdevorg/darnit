# Packaging a third-party darnit plugin

This guide is for teams who want to ship their own compliance framework on top of darnit — your org's internal policy, a regulator's framework, a CIS benchmark, a SLSA-style supply-chain checklist, anything that can be expressed as a set of controls with pass logic.

> **Worked example**: every code block below has a working twin at [`packages/darnit-hello/`](../packages/darnit-hello/). Copy that whole directory if you'd rather start from a known-good baseline than build piece-by-piece.

## What you'll build

A Python package that:

1. Declares an entry point on the `darnit.implementations` group.
2. Exposes a `register()` callable that returns an instance of a class conforming to the `darnit.core.plugin.ComplianceImplementation` protocol.
3. Ships a `<name>.toml` config file that defines the controls themselves (TOML-First Architecture — see the project constitution).
4. Optionally publishes to PyPI (or a private index, or a git URL) so users can `pip install <your-plugin>` and have darnit auto-discover it.

That's it. There's no plugin manifest beyond `pyproject.toml`, no service to register with, no callback to wire up. The framework's discovery layer walks Python entry points at startup.

---

## Layout

```
your-plugin/
├── pyproject.toml                       # Package metadata + entry point
├── README.md                            # User-facing docs
└── src/your_plugin/
    ├── __init__.py                      # register() + get_framework_path()
    ├── implementation.py                # YourImplementation class
    └── your_framework.toml              # Source of truth for controls
```

> **Important**: place the TOML config **inside** the Python package directory (`src/your_plugin/your_framework.toml`), not at the package root. Hatchling auto-includes everything inside the package source in the wheel, so the file ships with `pip install` automatically. Putting the TOML at the package root (next to `pyproject.toml`) and using `[tool.hatch.build.targets.wheel.force-include]` to copy it is fragile — easy to miss, easy to misconfigure. Co-locating it with the Python files also lets `get_framework_path()` use a simple `Path(__file__).parent / "your_framework.toml"` instead of climbing up the directory tree.

---

## Step 1 — `pyproject.toml`

The two entry-point blocks are the only darnit-specific bits. Everything else is standard Python packaging metadata.

```toml
[project]
name = "darnit-your-framework"
version = "0.1.0"
description = "Brief description of what your framework checks"
readme = "README.md"
requires-python = ">=3.11"
license = "Apache-2.0"
dependencies = [
    "darnit-core>=0.1.0",
]

# The framework discovers your plugin via these entry points.
[project.entry-points."darnit.implementations"]
your-framework = "your_plugin:register"            # slug = module:callable

[project.entry-points."darnit.frameworks"]
your-framework = "your_plugin:get_framework_path"  # resolves the TOML for --framework

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/your_plugin"]

# Note: because your_framework.toml lives INSIDE src/your_plugin/, hatchling
# bundles it automatically — no [tool.hatch.build.targets.wheel.force-include]
# block needed.
```

Use the same name for both entry points. Pass that name to the CLI with `--framework your-framework`.

---

## Step 2 — `__init__.py`

`register()` returns the implementation instance. `get_framework_path()` tells darnit where to find the framework TOML.

```python
"""your-framework — plugin for darnit."""

from pathlib import Path

from .implementation import YourImplementation


def register() -> YourImplementation:
    """Entry point called by darnit plugin discovery.

    Return an INSTANCE (not the class) of your implementation.
    """
    return YourImplementation()


def get_framework_path() -> Path:
    """Entry point for framework TOML config discovery."""
    return Path(__file__).parent / "your_framework.toml"
```

---

## Step 3 — `implementation.py`

The class needs to satisfy the [`ComplianceImplementation` protocol](../packages/darnit/src/darnit/core/plugin.py): four identity properties and `get_framework_config_path()`. Controls, SARIF rules, and remediations come from the TOML file, not from the class. `register_handlers()` is optional; it is the hook where a plugin registers its own Python step types and MCP tool handlers (see [The three-layer architecture](#the-three-layer-architecture)).

```python
from __future__ import annotations
from pathlib import Path


class YourImplementation:
    @property
    def name(self) -> str:
        return "your-framework"

    @property
    def display_name(self) -> str:
        return "Your Framework — Human-Readable Name"

    @property
    def version(self) -> str:
        return "0.1.0"

    @property
    def spec_version(self) -> str:
        return "Your Spec v1.0"  # e.g., "OSPS v2025.10.10"

    def get_framework_config_path(self) -> Path | None:
        return Path(__file__).parent / "your_framework.toml"

    def register_handlers(self) -> None:
        # Optional. A TOML-only plugin has nothing to register.
        return None
```

`get_all_controls`, `get_controls_by_level`, `get_rules_catalog`, `get_remediation_registry`, and `register_controls` are no longer part of the protocol (removed in 0.2.0). A plugin that still defines them is discovered as before; the framework does not call them.

The protocol is `@runtime_checkable`, so you can self-test:

```python
from darnit.core.plugin import ComplianceImplementation
assert isinstance(YourImplementation(), ComplianceImplementation)
```

---

## Step 4 — `your_framework.toml`

This is where the work happens. Each control declares its identity, its pass logic (the 4-phase sieve pipeline), and optionally its remediation.

```toml
[metadata]
name = "your-framework"
display_name = "Your Framework — Human-Readable Name"
version = "0.1.0"
spec_version = "Your Spec v1.0"
description = "What this framework checks for."

# Optional MCP integration. Each [mcp.tools.<name>] block creates an MCP
# tool the calling agent can invoke. `builtin = "audit"` aliases the
# framework-provided audit tool for your plugin's namespace.
[mcp]
name = "your-framework"
description = "Run your-framework's compliance checks."

[mcp.tools.audit_your_framework]
builtin = "audit"
description = "Run your-framework's compliance audit."

# A control. The ID is any string; convention is <DOMAIN>-<NN>.<NN>.
[controls."YF-01.01"]
name = "ReadmeExists"
description = "Repository must have a top-level README."
tags = { level = 1, domain = "YF" }

# Pass logic. Each [[controls.X.passes]] entry is one phase of the sieve.
# The framework tries them in order; the first conclusive result wins.
# Built-in handlers: file_exists, exec, gh_api, pattern, manual. Plugin
# handlers can be registered in implementation.py via register_handlers().
[[controls."YF-01.01".passes]]
handler = "file_exists"
files = ["README.md", "README.rst", "README"]
description = "A README file exists at the repo root."

# Manual fallback — surfaces steps for a reviewer, never auto-passes.
[[controls."YF-01.01".passes]]
handler = "manual"
steps = [
    "Confirm a README file exists at the repository root.",
    "If missing, create one summarising the project.",
]

# Optional remediation. Every remediation previews by default and applies
# only what it previewed. `safe = false` (default true) would make each step
# need its own approval.
[[controls."YF-01.01".remediation.handlers]]
handler = "file_create"
path = "README.md"
content = "# My Project\n\n(Auto-created stub. Replace with real content.)\n"
description = "Create a minimal README stub."
```

### Sieve handlers reference

| Handler | What it does | Required fields |
|---|---|---|
| `file_exists` | FAIL if no listed file exists; a present file is evidence, or PASS with `existence = true` | `files: list[str]` |
| `exec` | Run a command; PASS/FAIL by exit code (or CEL expression) | `command: list[str]`, `pass_exit_codes`, optional `expr` |
| `pattern` | Search one or more files for a regex | `files`, `pattern`, optional `fail_on_miss` |
| `manual` | Human review required; never auto-PASSES | `steps: list[str]` |

Built-in remediation handlers: `file_create`, `exec`, `platform_setting`, `project_update`, `yaml_inject`, `manual`. A platform change is declared as a requirement (`platform_setting`), never a payload; an `exec` remediation changes only working-tree files and is previewable when it declares `effects = "working_tree"` and `offline = true`. Custom Python handlers can be registered via `register_handlers()`; a remediation handler should register with `supports_plan=True` and return its planned file changes instead of writing (see `docs/architecture/framework-design.md` 4.2 and [`packages/darnit-baseline/`](../packages/darnit-baseline/) for examples).

### CEL expressions

Both `exec` and `gh_api` passes can use [CEL](https://github.com/google/cel-spec) for richer pass logic:

```toml
[[controls."YF-02.01".passes]]
handler = "exec"
command = ["gh", "api", "/repos/{owner}/{repo}"]
output_format = "json"
expr = 'output.json.private == false && output.json.archived == false'
```

CEL syntax is C/Java-style (`&&`, `||`, `!`, NOT Python's `and`/`or`/`not`). Backslashes in TOML literal strings are literal: `\\.` matches a literal dot, not `\\\\.` (over-escaping is a common gotcha).

---

## Step 5 — install and test locally

```bash
# Editable install
pip install -e .

# Confirm darnit discovers your plugin
darnit plan --framework your-framework
# → YF-01.01: ReadmeExists

# Run the audit against a sample repo
darnit audit --framework your-framework /path/to/sample/repo
```

Note: If your installed `darnit-core` is older than 0.2.0 (for example 0.1.1, see #1173), install it from a local darnit checkout alongside your plugin (`pip install -e /path/to/darnit/packages/darnit -e .`) so plugin discovery loads your implementation.

For a programmatic smoke test:

```python
from importlib.metadata import entry_points

eps = [ep for ep in entry_points(group="darnit.implementations") if ep.name == "your-framework"]
assert len(eps) == 1, f"Expected exactly one 'your-framework' implementation, got {len(eps)}"

impl = eps[0].load()()  # call register()
assert impl.name == "your-framework"
assert impl.get_framework_config_path().exists()
```

---

## Step 6 — publish

### To PyPI (public)

The Trusted Publishing + Sigstore signing recipe in [`docs/install/pypi.md`](install/pypi.md) applies one-to-one. Configure Trusted Publishing for your project on `pypi.org/manage/account/publishing/`, then run a release workflow that calls `pypa/gh-action-pypi-publish` with `attestations: true`. Same chain of trust darnit's own packages use.

### To a private index

Standard Python packaging — `twine upload --repository <name>` or your platform's equivalent. Tell users to add the index in their `pip` config; darnit doesn't care where the package came from, only that the entry point resolves.

### Via git (no index)

```bash
pip install git+https://github.com/your-org/darnit-your-framework@v0.1.0
```

This works but bypasses the signing chain. Fine for development; not recommended for production deployment.

---

## Signing and the `[plugins]` allow-list

darnit does not verify plugin signatures (framework-design 6.6). Installing your package is the user's decision to trust it, so publish it in a form installers can verify: PyPI with trusted publishing produces PEP 740 attestations that can be verified before installing.

Operators choose which installed plugins darnit loads in operator configuration (`~/.config/darnit/config.toml`, or the file named by `--operator-config`; it is never read from the audited repository):

```toml
[plugins]
allowed = ["openssf-baseline", "your-framework"]
```

The names are your entry point names in `darnit.implementations` and `darnit.frameworks`, so keep them equal to your implementation and framework names. An empty or absent list allows every installed plugin. A plugin left out is not loaded at all: its entry points are not imported, and its step types are not registered.

---

## Testing

The darnit test scaffolding in [`packages/darnit-testchecks/`](../packages/darnit-testchecks/) demonstrates the patterns. The two most useful for a third-party plugin:

1. **Smoke discovery test** — `pip install -e .` your plugin in CI, then assert the entry point resolves and `register()` returns a protocol-conforming instance.
2. **End-to-end audit test** — fixture a small repo (a real one if you want, or a `tmp_path` skeleton), run `darnit audit --framework your-framework`, assert specific controls produce the expected status.

---

## The three-layer architecture

When your plugin grows beyond TOML-only checks, you may want to add Python handlers. darnit follows a three-layer architecture; understand which layer your custom code lives in before reaching for an abstraction.

| Layer | What it does | Built-in handlers | Plugin extension |
|---|---|---|---|
| **1. Checking** (sieve passes) | Determines if a control passes/fails | `file_exists`, `exec`, `gh_api`, `pattern`, `manual` | Register Python functions via `register_handlers()` |
| **2. Remediation** | Previews, then fixes failing controls | `file_create`, `exec`, `platform_setting`, `project_update`, `yaml_inject`, `manual` | Register Python functions for complex remediation |
| **3. MCP tools** | Exposes functionality to calling agents | `audit`, `list_controls` | Register custom Python handlers via `register_handlers()` |

"Built-in" means different things at each layer. Don't conflate them.

See `CLAUDE.md` "Three-Layer Architecture" for the canonical reference.

---

## Common gotchas

- **`register()` must return an INSTANCE**, not the class. `return YourImplementation()`, not `return YourImplementation`.
- **TOML control IDs must be unique within your plugin** (the framework deduplicates by ID, with TOML overriding Python registrations).
- **Backslashes differ between a CEL `expr` and a `regex` step `pattern`.** In a TOML literal string, write a regex inside CEL `matches()` with two backslashes (`'\\.'`, `'\\b'`), because CEL turns `\\` into one backslash and expands escapes such as `\b` (backspace) itself. A `regex` or `pattern` step's `pattern` goes to Python's `re` with no CEL layer, so there `'\\.'` means a backslash and any character; use `'\.'`. See the [CEL reference](getting-started/cel-reference.md#toml-string-escaping).
- **The framework imports your `register()` lazily** — don't do heavy work at module import time. If you need expensive setup, do it inside `register()` or lazily inside the methods that need it.
- **Register handlers in `register_handlers()`, not at import or in `register()`.** The framework calls `register_handlers()` on every audit and whenever loading your framework needs a step type that is not registered, so your step types survive a registry reset and a cached discovery. Registering at module import works but the framework cannot see it. A method named `register_sieve_handlers()` is still called for compatibility with older plugins; new plugins should not use it.
- **The plugin slug (entry-point key) and the `name` property in your implementation must match** — both should equal your framework's slug. If they diverge, `--framework` finds your TOML but not your implementation, so your step types are never registered; discovery logs a warning naming both.

---

## Reference plugins in this repo

| Plugin | Purpose | Read it for |
|---|---|---|
| [`packages/darnit-hello/`](../packages/darnit-hello/) | Single-control toy plugin | The minimum viable shape — copy this to bootstrap |
| [`packages/darnit-baseline/`](../packages/darnit-baseline/) | OpenSSF Baseline (production) | TOML+Python handlers, multi-level scoring, custom MCP tools, remediation suite |
| [`packages/darnit-gittuf/`](../packages/darnit-gittuf/) | Gittuf policy checks | Compact real-world plugin (3 controls), Python handlers |
| [`packages/darnit-amber/`](../packages/darnit-amber/) | Scientific reproducibility checks | Custom step types registered in `register_handlers()`, corpus-tested handlers |

---

## Composition vs forking

If your goal is "OpenSSF Baseline + a few of our own controls + an override or two" rather than a wholly new compliance standard, **don't build a plugin from scratch — compose one in TOML**. A composite implementation declares which controls it pulls from already-installed sources (levels, named IDs, or tag-based slices), adds inline controls of its own, and optionally overrides specific fields without forking. The framework resolves all of that at registration time and the rest of the framework sees a normal flat control set.

- [Composition quickstart](../specs/013-plugin-composition/quickstart.md) — the canonical end-to-end walkthrough
- [Composition spec](../specs/013-plugin-composition/spec.md) — full requirements (FR-001..FR-018, user stories, edge cases)
- [TOML schema contract](../specs/013-plugin-composition/contracts/toml-schema.md) — `[[compose]]`, `[overrides."ID"]`, `allow_conflicts`, field-by-field semantics
- [Implementation Guide §12](IMPLEMENTATION_GUIDE.md#12-composition-assembling-implementations-from-other-implementations) — when-to-compose-vs-fork, conflict-resolution escape hatches, provenance contract

Composition keeps you upgrade-current on upstream changes (their pass logic and remediation flow through automatically); a fork takes upstream code captive. Reach for a fork only if you need to fundamentally re-author pass logic or maintain semantically divergent behavior.

---

## See also

- [Handler Authoring Guide](HANDLER_AUTHORING.md) -- Writing custom handlers and [how control results are concluded](HANDLER_AUTHORING.md#8-how-control-results-are-concluded)
- [Project constitution](../.specify/memory/constitution.md) — TOML-First Architecture, Plugin Separation rules
- [`CLAUDE.md`](../CLAUDE.md) — project-wide development guidelines
- [`docs/install/pypi.md`](install/pypi.md) — Trusted Publishing + Sigstore signing setup
- [Agent Skills standard](https://agentskills.io) — the open standard for skills (separate from darnit plugins, but related when packaging skills that interact with darnit)
