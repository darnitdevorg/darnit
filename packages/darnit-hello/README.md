# darnit-hello

A **minimal worked example** of a third-party darnit compliance implementation. Not a real compliance framework — this package exists purely as a copy-paste starter for teams who want to build their own darnit plugins.

For the step-by-step packaging guide, see [`docs/packaging-plugins.md`](https://github.com/kusari-oss/darnit/blob/main/docs/packaging-plugins.md) in the darnit repo.

## What it contains

- Two controls: **`HELLO-01.01 ReadmeExists`** — verifies the repository has a top-level `README` file — and **`HELLO-02.01 LicenseExists`**, which shows the `existence = true` ceiling for a requirement that a file is literally present.
- One remediation: auto-creates a stub `README.md` if missing.
- One MCP tool: `audit_hello`, an alias for the built-in `audit`.
- A starter corpus in [`tests/darnit_hello/corpus/`](https://github.com/darnitdevorg/darnit/tree/main/tests/darnit_hello/corpus) and a gate in `tests/darnit_hello/test_hello_corpus.py`, using the shared `darnit.testing` toolkit.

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
pip install -e packages/darnit-hello

# Confirm darnit discovers it
darnit list-controls --implementation hello
# → HELLO-01.01 ReadmeExists
# → HELLO-02.01 LicenseExists

# Run the audit
darnit audit --implementation hello
```

## Testing your checks

The plugin ships with a small adversarial corpus and a gate:

```bash
uv run pytest tests/darnit_hello/corpus/ -v
```

The fixtures label each control `PASS`, `FAIL`, `NOT_PASS`, or `N/A`, and the
gate fails when a step allowed to conclude `PASS` claims a false `PASS`. Copy
the corpus directory and `test_hello_corpus.py` into your own plugin; the
runner is framework-neutral and lives in `darnit-core` as `darnit.testing`.
See [Testing your plugin's checks](https://github.com/darnitdevorg/darnit/blob/main/docs/plugin-authoring/testing-your-plugin.md)
for the fixture format.

## Using as a starting point

1. Copy `packages/darnit-hello/` to your own repo (or fork darnit and rename).
2. Rename `darnit_hello` → `<your_package>` throughout (the package directory, `__init__.py`, `implementation.py`, and `pyproject.toml`'s `name` + entry-point keys).
3. Replace `hello.toml` with your own framework + controls. The TOML schema is documented in [`docs/packaging-plugins.md`](https://github.com/kusari-oss/darnit/blob/main/docs/packaging-plugins.md).
4. Publish to PyPI (or a private index), and darnit will discover it on any host where both are installed.

## Where to go next

`darnit-hello` is the plugin template: deliberately the smallest plugin that the framework will discover, audit, and report against. Read this one first. Once you understand the entry-point + ComplianceImplementation surface, look at `darnit-amber` and `darnit-gittuf` for custom step types registered in `register_handlers()`, and `darnit-baseline` for a full framework. (`darnit-testchecks` is a test-only plugin, not a template.)

## License

Apache-2.0.
