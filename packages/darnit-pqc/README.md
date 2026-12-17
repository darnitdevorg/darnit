# darnit-pqc

Post-Quantum Cryptography (PQC) readiness plugin for `darnit` (#840).

This package adds the `pqc` compliance framework and currently implements `PQ-01` (cryptographic inventory with scan coverage) plus explicit CycloneDX 1.6 CBOM export (`export_pqc_cbom`).

## Usage

Run an audit against a repository:

```bash
uv run darnit audit --framework pqc /path/to/repo
```

Audits are read-only and never write files on their own. To export a CycloneDX 1.6 JSON CBOM, call the `export_pqc_cbom` MCP tool (or Python helper `darnit_pqc.mcp_tools.export_pqc_cbom`) with an explicit `output_path`.
