# Implementation Development

This guide covers how to create and modify compliance implementations (plugins) for the darnit framework. Read this if you want to add controls to the existing OpenSSF Baseline implementation or create a new compliance framework plugin.

## TOML-First Architecture

All controls MUST be defined in the implementation's TOML configuration file. Python code is NOT the source of truth for control metadata.

- New controls are defined entirely in TOML with passes, metadata, severity, and help URLs
- CEL expressions in TOML follow documented escaping rules (see [CEL Reference](cel-reference.md))
- TOML controls overwrite any Python-registered controls

## Control Definition Format

Each control is defined under `[controls."CONTROL-ID"]` in the TOML file:

```toml
[controls."MS-DOC-01"]
name = "ReadmeExists"
description = "Project must have a README file"
tags = { level = 1, domain = "DOC", documentation = true }
docs_url = "https://example.com/mystandard#MS-DOC-01"
help_md = """Create a README.md file in the repository root.

**Remediation:**
1. Create README.md with project description
2. Include usage instructions
"""
```

### Control metadata fields

| Field | Required | Purpose |
|-------|----------|---------|
| `name` | Yes | Short identifier |
| `description` | Yes | Human-readable description |
| `tags` | Yes | Must include `level` (integer) and `domain` (string) |
| `docs_url` | No | Link to the standard's documentation |
| `help_md` | No | Markdown help text shown on failure |
| `when` | No | Preconditions for when this control applies |

### `when` clauses

Controls can declare preconditions. If not met, the control is **skipped** (not failed):

```toml
[controls."MS-CI-01"]
name = "SecureWorkflowInputs"
description = "Workflows handle untrusted inputs safely"
when = { ci_provider = "github" }
```

The `when` keys are matched against resolved project context (auto-detected `auto_detect = true` keys or confirmed keys). Missing or unknown keys do not skip a control. See [How a Control's Result Is Concluded](../plugin-authoring/control-conclusions.md#4-making-a-control-na-detected-context-and-when) for adding a detected context key that makes a control `N/A`.

## Pass Types

Controls define one or more `[[passes]]` entries. The sieve pipeline executes them in order, stopping at the first conclusive result.

### file_exists

Check if any listed file exists:

```toml
[[controls."MS-SEC-01".passes]]
handler = "file_exists"
files = ["SECURITY.md", ".github/SECURITY.md", "docs/SECURITY.md"]
```

### exec (external command)

Run a CLI command and evaluate the result:

```toml
[[controls."MS-AC-01".passes]]
handler = "exec"
command = ["gh", "api", "/orgs/$OWNER"]
pass_exit_codes = [0]
fail_exit_codes = [1]
output_format = "json"
expr = 'output.json.two_factor_requirement_enabled == true'
timeout = 30
```

Variable substitution: `$PATH` (local repo), `$OWNER`, `$REPO`, `$BRANCH`, `$CONTROL`.

### pattern (regex matching)

Search file contents with regex:

```toml
[[controls."MS-DOC-02".passes]]
handler = "pattern"
files = ["SECURITY.md", ".github/SECURITY.md"]
pattern = { patterns = { security_contact = '([\w.-]+@[\w.-]+\.\w+|security\s*contact)' } }
expr = 'output.any_match'
```

### manual (human verification)

Always returns INCONCLUSIVE with steps for human review:

```toml
[[controls."MS-DOC-02".passes]]
handler = "manual"
steps = [
    "Open SECURITY.md",
    "Verify it contains a clear contact method",
    "Confirm the contact method is monitored",
]
```

## Remediation in TOML

Controls can define declarative remediation steps, an ordered list under
`[[controls."ID".remediation.handlers]]`. Every remediation previews by default
(plan mode: computes the changes, writes nothing) and an apply writes exactly
what was previewed. See `docs/architecture/framework-design.md` sections 4 and 15
and the "Remediation in TOML" section of `docs/IMPLEMENTATION_GUIDE.md`.

### file_create

```toml
[[controls."MS-SEC-01".remediation.handlers]]
handler = "file_create"
path = "SECURITY.md"
template = "security_policy"
overwrite = false
project_reference = "security.policy"   # optional: record the created file in .project/
```

### exec

```toml
[[controls."MS-BR-01".remediation.handlers]]
handler = "exec"
command = ["zizmor", "--fix=all", "--offline", "$PATH"]
pass_exit_codes = [0]
timeout = 60
effects = "working_tree"   # with offline = true, the step can be previewed
offline = true
```

An exec remediation changes only working-tree files, never platform settings.

### platform_setting

```toml
[[controls."MS-AC-01".remediation.handlers]]
handler = "platform_setting"
target = "branch_protection"
require = { require_pull_request = true, require_approvals = 1 }
```

A requirement, not a payload: darnit reads the current settings, changes only
what is missing without weakening anything, and writes only an approved change
under the operator's remediation policy.

### project_update

Update `.project/` after a successful remediation:

```toml
[controls."MS-SEC-01".remediation.project_update]
set = { "security.policy.path" = "SECURITY.md" }
```

## Templates

Templates are content blocks used by remediation actions:

```toml
[templates.security_policy]
description = "Standard SECURITY.md template"
content = """# Security Policy

## Reporting a Vulnerability

Report vulnerabilities by emailing security@$OWNER.example.com.
We will respond within 48 hours.
"""
```

Templates support `$OWNER` and `$REPO` variable substitution.

## Custom Python Handlers

When built-in pass types aren't enough, write custom sieve handlers.

### Handler signature

```python
from typing import Any
from darnit.sieve.handler_registry import HandlerContext, HandlerResult, HandlerResultStatus

def my_handler(config: dict[str, Any], context: HandlerContext) -> HandlerResult:
    """Check something and return a result."""
    return HandlerResult(
        status=HandlerResultStatus.PASS,
        message="Check passed",
        confidence=1.0,
        evidence={"key": "value"},
    )
```

- `config`: All fields from the TOML `[[passes]]` entry (minus `handler`, `shared`, `phase`)
- `context`: Framework-provided context (repo path, control ID, evidence, project context)

### Registering handlers

Register from your implementation class's `register_handlers()` method, the hook the framework calls before it loads or audits your framework (framework-design.md 6.4):

```python
from darnit.sieve.handler_registry import get_sieve_handler_registry

def register_handlers(self):
    registry = get_sieve_handler_registry()
    registry.set_plugin_context(self.name)

    registry.register("my_check", "deterministic", my_handler,
                       description="My custom check",
                       ceiling={"fail"})

    registry.set_plugin_context(None)  # Always clear when done
```

`ceiling` is the most a step type may conclude. Without it, results are evidence
only (unless a TOML step records a `promotion`), and a control that nothing else
concludes ends as WARN. Steps that decide from file presence or text register
`{"fail"}` (framework-design.md 3.0.1). Register `{"pass", "fail"}` only when the
step measures the whole requirement, such as a platform API call. For worked
examples of ceilings, `existence = true`, `concludes`, corpus-backed
`promotion`, and why empty scans do not conclude `PASS` or `N/A`, see
[How a Control's Result Is Concluded](../plugin-authoring/control-conclusions.md).

Then reference in TOML:

```toml
[[controls."MS-LIC-01".passes]]
handler = "my_check"
file_extensions = [".py", ".js"]   # → config["file_extensions"]
```

### Handler result statuses

| Status | Meaning | When to use |
|--------|---------|-------------|
| `PASS` | Control satisfied | Positively verified compliance (concludes only when `"pass"` is in the step's effective set) |
| `FAIL` | Control NOT satisfied | Positively verified non-compliance (concludes only when `"fail"` is in the step's effective set) |
| `WARN` | Determined insufficient to pass | Handler read the evidence and determined it is not enough (concludes under `"fail"` permission; never use for "unsure") |
| `INCONCLUSIVE` | Cannot determine | Handler is unsure or gathered partial signals; let the next handler try |
| `ERROR` | Handler malfunction | Measurement failed (missing tool, auth, timeout); set `error_class`, never concludes |

See [How a Control's Result Is Concluded](../plugin-authoring/control-conclusions.md#1-the-five-outcomes-and-when-a-control-ends-warn) for when a control ends `WARN` and how artifacts are exported without writing during audits.

## Entry Point Configuration

Register your implementation via Python entry points in `pyproject.toml`:

```toml
[project.entry-points."darnit.implementations"]
my-framework = "my_package:register"
```

The `register()` function returns an instance of your implementation class:

```python
# my_package/__init__.py
def register():
    from .implementation import MyImplementation
    return MyImplementation()
```

## MCP Tool Handlers

To expose custom tools to AI assistants, implement `register_handlers()` on your implementation class:

```python
def register_handlers(self) -> None:
    from darnit.core.handlers import get_handler_registry
    from . import tools

    registry = get_handler_registry()
    registry.set_plugin_context(self.name)
    registry.register_handler("my_tool", tools.my_tool)
    registry.set_plugin_context(None)
```

Then reference in TOML:

```toml
[mcp.tools.my_tool]
handler = "my_tool"
description = "Run my custom tool"
```

## Reference Implementation

The OpenSSF Baseline implementation (`packages/darnit-baseline/`) is the canonical example:

| File | What to learn |
|------|---------------|
| `openssf-baseline.toml` | TOML config with 62 controls, templates, context definitions |
| `src/darnit_baseline/implementation.py` | ComplianceImplementation class |
| `src/darnit_baseline/__init__.py` | register() function |
| `pyproject.toml` | Entry point configuration |

## Next Steps

- [How a Control's Result Is Concluded](../plugin-authoring/control-conclusions.md) — Outcomes, ceilings, `promotion`, empty scans, `when`-based `N/A`, and artifact tools
- [CEL Reference](cel-reference.md) — CEL expression syntax and pitfalls
- [Tutorial: Add a New Control](../tutorials/add-new-control.md) — Step-by-step walkthrough
- [Tutorial: Create a New Implementation](../tutorials/create-new-implementation.md) — Build a plugin from scratch
- [Testing Guide](testing.md) — Testing your implementation
- [Composition Quickstart](../../specs/013-plugin-composition/quickstart.md) — Assemble an implementation from slices of other installed implementations in TOML, without writing Python composition code
- Back to [Getting Started](README.md)
