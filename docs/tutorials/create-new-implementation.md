# Tutorial: Create a New Compliance Implementation

This tutorial walks you through creating a brand new compliance framework plugin for darnit from scratch. By the end, you'll have a working plugin that the framework discovers and can audit against.

**Time**: ~40 minutes
**Prerequisites**: [Environment Setup](../getting-started/environment-setup.md) complete

## What We'll Build

We'll create `darnit-hygiene`, a simple "code hygiene" compliance framework with two controls:
- `HYG-01`: Project must have a README
- `HYG-02`: Project must have a LICENSE file

## Step 1: Create the Package Directory

```bash
cd /path/to/darnit
mkdir -p packages/darnit-hygiene/src/darnit_hygiene
```

## Step 2: Create pyproject.toml

Create `packages/darnit-hygiene/pyproject.toml`:

```toml
[project]
name = "darnit-hygiene"
version = "0.1.0"
description = "Code hygiene compliance checks for darnit"
requires-python = ">=3.11"
dependencies = [
    "darnit-core>=0.1.0",
]

[project.entry-points."darnit.implementations"]
hygiene = "darnit_hygiene:register"

[project.entry-points."darnit.frameworks"]
hygiene = "darnit_hygiene:get_framework_path"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/darnit_hygiene"]
```

The critical part is the entry point:
```toml
[project.entry-points."darnit.implementations"]
hygiene = "darnit_hygiene:register"
```

This tells darnit to call `darnit_hygiene.register()` when discovering implementations.

The second entry point, `darnit.frameworks`, tells darnit where to find
`hygiene.toml`. `darnit audit --framework hygiene` and `darnit serve --framework hygiene`
look the framework up through it, so without it they fail with
`Framework 'hygiene' not found`.

The package that provides darnit is published as `darnit-core`, so that is the
dependency name. Inside the darnit repository it resolves to the local
`packages/darnit` workspace member.

## Step 3: Create the TOML Configuration

Create `packages/darnit-hygiene/src/darnit_hygiene/hygiene.toml`, next to the
implementation module, so it ships inside the package:

```toml
[metadata]
name = "hygiene"
display_name = "Code Hygiene Standard"
version = "0.1.0"
schema_version = "0.1.0-alpha"
spec_version = "Hygiene v1.0"
description = "Basic code hygiene checks for any project"

# Templates for remediation
[templates.readme]
description = "Basic README template"
content = """# $REPO

A brief description of this project.

## Getting Started

TODO: Add getting started instructions.

## License

See LICENSE file.
"""

# Control 1: README exists
[controls."HYG-01"]
name = "ReadmeExists"
description = "Project must have a README file"
tags = { level = 1, domain = "DOC" }
help_md = """Create a README.md file in the project root with a description of your project."""

[[controls."HYG-01".passes]]
handler = "file_exists"
files = ["README.md", "README.rst", "README.txt", "README"]
# HYG-01 only requires that a README exists, so a present file concludes PASS.
# Without this line, a found README is recorded as evidence only and the
# control ends as WARN.
existence = true

[[controls."HYG-01".passes]]
handler = "manual"
steps = ["Check repository root for a README file"]

[[controls."HYG-01".remediation.handlers]]
handler = "file_create"
path = "README.md"
template = "readme"
overwrite = false

# Control 2: LICENSE exists
[controls."HYG-02"]
name = "LicenseExists"
description = "Project must have a LICENSE file"
tags = { level = 1, domain = "LE" }
help_md = """Create a LICENSE file in the project root. Choose an appropriate open source license."""

[[controls."HYG-02".passes]]
handler = "file_exists"
files = ["LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"]
existence = true

[[controls."HYG-02".passes]]
handler = "manual"
steps = ["Check repository root for a LICENSE file"]

# The license is the project's decision, so the remediation gives steps
# instead of creating a file with a default license.
[[controls."HYG-02".remediation.handlers]]
handler = "manual"
steps = ["Choose the project's license", "Add its full text as LICENSE in the repository root"]

# MCP Tools (built-in)
[mcp.tools.audit]
builtin = "audit"
description = "Run code hygiene audit"

[mcp.tools.list_controls]
builtin = "list_controls"
description = "List all hygiene controls"
```

## Step 4: Create the Implementation Class

Create `packages/darnit-hygiene/src/darnit_hygiene/implementation.py`:

```python
"""Code Hygiene compliance implementation for darnit."""

from pathlib import Path


class HygieneImplementation:
    """Code Hygiene Standard implementation."""

    @property
    def name(self) -> str:
        return "hygiene"

    @property
    def display_name(self) -> str:
        return "Code Hygiene Standard"

    @property
    def version(self) -> str:
        return "0.1.0"

    @property
    def spec_version(self) -> str:
        return "Hygiene v1.0"

    def get_framework_config_path(self) -> Path | None:
        # hygiene.toml sits next to this module; importlib.resources finds it
        # under both editable and wheel installs.
        from importlib.resources import files

        return Path(str(files(__package__) / "hygiene.toml"))

    def register_handlers(self) -> None:
        """Optional hook for custom step types and MCP tool handlers.

        Every control in hygiene.toml uses built-in step types, so there is
        nothing to register. Controls, SARIF rules, and remediations all come
        from hygiene.toml.
        """
```

## Step 5: Create the Register Function

Create `packages/darnit-hygiene/src/darnit_hygiene/__init__.py`:

```python
"""darnit-hygiene: Code Hygiene compliance checks."""

from pathlib import Path


def register():
    """Register the Hygiene implementation with darnit.

    Called by darnit's plugin discovery via entry points.
    """
    from .implementation import HygieneImplementation

    return HygieneImplementation()


def get_framework_path() -> Path:
    """Return the path to hygiene.toml, for the darnit.frameworks entry point."""
    return Path(__file__).parent / "hygiene.toml"
```

## Step 6: Verify the File Structure

Your package should look like this:

```bash
ls -R packages/darnit-hygiene/
```

Expected output:

```
packages/darnit-hygiene/:
pyproject.toml  src

packages/darnit-hygiene/src:
darnit_hygiene

packages/darnit-hygiene/src/darnit_hygiene:
__init__.py  hygiene.toml  implementation.py
```

## Step 7: Install the Package

Install the new package in development mode:

```bash
uv pip install -e packages/darnit-hygiene
```

Expected output:

```
Resolved X packages in Xms
Installed 1 package in Xms
 + darnit-hygiene==0.1.0 (from file:///path/to/darnit/packages/darnit-hygiene)
```

If you are following this tutorial inside the darnit repository, `packages/*`
are uv workspace members, so the new package is added to `uv.lock`. Don't
commit that `uv.lock` change.

## Step 8: Verify Plugin Discovery

Check that darnit discovers your new implementation:

```bash
uv run python -c "
from darnit.core.discovery import discover_implementations
impls = discover_implementations()
for name, impl in impls.items():
    print(f'{name}: {impl.display_name} v{impl.version}')
"
```

Expected output: your plugin appears in the list, next to the other installed
plugins (for example `openssf-baseline` and `hello`):

```
hygiene: Code Hygiene Standard v0.1.0
```

## Step 9: Run an Audit

Test against a repository:

```bash
# Create a test repo without README or LICENSE
mkdir -p /tmp/test-hygiene && cd /tmp/test-hygiene && git init

# Audit with the hygiene framework
cd /path/to/darnit
uv run darnit audit /tmp/test-hygiene --framework hygiene
```

Expected: Both `HYG-01` and `HYG-02` show FAIL (no README or LICENSE in the test repo).

Now add a README and re-audit:

```bash
echo "# Test Project" > /tmp/test-hygiene/README.md
uv run darnit audit /tmp/test-hygiene --framework hygiene
```

Expected: `HYG-01` now shows PASS, `HYG-02` still FAIL.

## Step 10: Test as MCP Server (Optional)

Serve the hygiene framework as an MCP server:

```bash
uv run darnit serve --framework hygiene
```

Or configure in Claude Code settings:

```json
{
  "mcpServers": {
    "hygiene": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/darnit", "darnit", "serve", "--framework", "hygiene"]
    }
  }
}
```

## Step 11: Clean Up

If this was just for learning, remove the package:

```bash
uv pip uninstall darnit-hygiene
rm -rf packages/darnit-hygiene
git checkout uv.lock
```

## Summary

You've created a complete compliance implementation by:

1. Creating a package with `pyproject.toml` and entry points
2. Writing a TOML configuration with controls, passes, templates, and remediation
3. Implementing the `ComplianceImplementation` protocol class
4. Writing the `register()` function
5. Installing and testing the plugin

The entire implementation was **TOML-first** — the Python code is minimal boilerplate. All control definitions, pass logic, templates, and remediation are in `hygiene.toml`.

## Next Steps

- [Implementation Development](../getting-started/implementation-development.md) — Custom handlers, CEL expressions, advanced features
- [CEL Reference](../getting-started/cel-reference.md) — Add CEL expressions to your controls
- [Tutorial: Add a New Control](add-new-control.md) — Add controls to an existing implementation
- Back to [Getting Started](../getting-started/README.md)
