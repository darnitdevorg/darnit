# darnit-pqc

Post-Quantum Cryptography (PQC) readiness plugin for `darnit` (#840).

This package adds the `pqc` compliance framework and currently implements `PQ-01` (cryptographic inventory with scan coverage) plus explicit CycloneDX 1.6 CBOM export (`export_pqc_cbom`).

## Usage

Run an audit against a repository:

```bash
uv run darnit audit --framework pqc /path/to/repo
```

Audits are read-only and never write files on their own. To export a CycloneDX 1.6 JSON CBOM, call the `export_pqc_cbom` MCP tool (or Python helper `darnit_pqc.mcp_tools.export_pqc_cbom`) with an explicit `output_path`. Without one, the CBOM is returned and nothing is written.

The tool replaces an existing file only when that file is a CycloneDX JSON BOM. With `merge=True` it keeps the BOM's other components and replaces the ones from an earlier export.

## What the inventory covers

`PQ-01` reports what was found and how much was scanned. It never concludes that a project is ready or that the inventory is complete.

- **Languages**: Python, Go, JavaScript, TypeScript, C and C++. Files in other recognized languages count against the coverage ratio.
- **Scope**: first-party code only. Tests, vendored and build directories are left out, and dependencies are not scanned.
- **Rules**: direct calls to common APIs (`hashlib`, `cryptography`, PyCryptodome, Go `crypto/*`, `node:crypto`, WebCrypto and OpenSSL). An algorithm chosen at run time, read from configuration or reached through a wrapper is not found.
- **External CBOMs**: a CycloneDX CBOM in the repository adds assets but not coverage, because it does not say what it scanned.
- **Suppressions**: `nosemgrep` comments in the audited repository are ignored.

An algorithm named without its parameter set (for example `ML-KEM`) is reported without an OID or a security category.
