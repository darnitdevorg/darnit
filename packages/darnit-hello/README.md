# darnit-hello

A **minimal worked example** of a third-party darnit compliance implementation. Not a real compliance framework — this package exists purely as a copy-paste starter for teams who want to build their own darnit plugins.

For the step-by-step packaging guide, see [`docs/packaging-plugins.md`](https://github.com/darnitdevorg/darnit/blob/main/docs/packaging-plugins.md) in the darnit repo.

## What it contains

- One control: **`HELLO-01.01 ReadmeExists`** — verifies the repository has a top-level `README` file.
- One remediation: auto-creates a stub `README.md` if missing.
- One MCP tool: `audit_hello`, an alias for the built-in `audit`.

Everything is defined in `hello.toml`. The Python side is the absolute minimum to satisfy the `darnit.core.plugin.ComplianceImplementation` protocol:

```
src/darnit_hello/
├── __init__.py           # register() + get_framework_path() entry points
├── implementation.py     # HelloImplementation class — protocol-conforming
└── hello.toml            # Source of truth for controls (bundled at install)
```

## Install (locally)

```bash
# From a darnit checkout
uv sync

# Confirm darnit discovers it
uv run darnit plan --framework hello
# → HELLO-01.01: ReadmeExists

# Run the audit
uv run darnit audit --framework hello
```

Use `uv` here rather than `pip install -e packages/darnit-hello`. Plain `pip` installs the released `darnit-core` from PyPI instead of the one in your checkout, and until 0.2.0 is out darnit then finds no implementation for `hello`. `uv sync` installs both from the checkout.

The audit reports `FAIL` if the repository has no top-level README. If it finds one, it reports `WARN` so a reviewer can check the contents.

## Using as a starting point

1. Copy `packages/darnit-hello/` to your own repo (or fork darnit and rename).
2. Rename `darnit_hello` → `<your_package>` throughout (the package directory, `__init__.py`, `implementation.py`, and `pyproject.toml`'s `name` + entry-point keys).
3. Replace `hello.toml` with your own framework + controls. The TOML schema is documented in [`docs/packaging-plugins.md`](https://github.com/darnitdevorg/darnit/blob/main/docs/packaging-plugins.md), and the rules for how step outcomes conclude controls (ceilings, `WARN`, `promotion`, `when`-based `N/A`, and artifact tools) are in [`docs/plugin-authoring/control-conclusions.md`](https://github.com/darnitdevorg/darnit/blob/main/docs/plugin-authoring/control-conclusions.md).
4. Publish to PyPI (or a private index), and darnit will discover it on any host where both are installed.

## Where to go next

`darnit-hello` is the plugin template: deliberately the smallest plugin that the framework will discover, audit, and report against. Read this one first, along with [`docs/plugin-authoring/control-conclusions.md`](https://github.com/darnitdevorg/darnit/blob/main/docs/plugin-authoring/control-conclusions.md) before adding controls or custom handlers. Once you understand the entry-point + ComplianceImplementation surface, look at `darnit-amber` and `darnit-gittuf` for custom step types registered in `register_handlers()`, and `darnit-baseline` for a full framework. (`darnit-testchecks` is a test-only plugin, not a template.)

## License

Apache-2.0.
