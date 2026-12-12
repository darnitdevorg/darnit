# darnit-testkit

Framework-neutral offline testing utilities for Darnit implementations.

## Installation

This package is included in the workspace development dependency group. Run `uv sync` from the repository root.

## Usage

```python
from pathlib import Path
from darnit_testkit.corpus import gate, load_framework, load_known_false_pass, run_corpus

corpus = Path("tests/my_plugin/corpus")
known_file = corpus / "known_false_pass.toml"
framework = load_framework("my-framework")
report = run_corpus(framework, corpus)
unexpected, stale = gate(report, load_known_false_pass(known_file))
```

## Corpus format

Each fixture directory requires a labels.toml file containing expected control outcomes.
- PASS: the control should pass.
- FAIL or NOT_PASS: the control must not conclude PASS.
- N/A: the requirement does not apply.

Optional fixture metadata supports recorded platform responses, stand-in tools, and plugin registration attempts.

## Execution

The runner copies fixtures into temporary directories and invokes Darnit audit APIs.
Platform calls use RecordedGhApi and a recording-backed GitHub CLI stub.
Execution is offline and deterministic. No model is consulted.
A control waiting for model judgment remains PENDING, not PASS.
Environment variables and registries are isolated or restored after each fixture.

## Reports and gates

`run_corpus(framework, corpus_root)` returns a CorpusReport with step outcomes, control results, violations, and a SHA-256 corpus version.
`gate(report, known_entries)` returns unexpected false PASS violations and stale allowlist entries.
Callers supply corpus and allowlist paths explicitly.

The repository scripts/corpus_report.py uses this package. Its defaults target OpenSSF Baseline; other frameworks can supply --framework, --corpus, and --known-false-pass.
