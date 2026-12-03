# Testing your plugin's checks

A check should only claim what it can substantiate. The shared corpus toolkit
in `darnit-core` lets any plugin author test checks against known examples,
measure their reliability, and prevent incorrect compliance claims — without
depending on the OpenSSF Baseline or copying its test suite.

The toolkit is importable as `darnit.testing` and ships with `darnit-core`:

```python
from darnit.testing import (
    CorpusReport,
    Framework,
    fixture_dirs,
    gate,
    load_framework,
    load_known_false_pass,
    run_corpus,
)
```

It is framework-neutral: it reads your framework's controls through the same
loader the audit uses, runs them against a directory of fixtures, and compares
the results with the fixture's human labels.

> **Worked example:** [`packages/darnit-hello/`](../../packages/darnit-hello/)
> ships a three-fixture corpus and a gate in `tests/darnit_hello/`. Copy that
> directory and its test module as the starting point for your own plugin.

## How it works

A **fixture** is a plain directory containing a small repository and a
`labels.toml` with the expected outcome for each control:

```text
tests/my_plugin/corpus/
|-- empty/                  # a repository with nothing in it
|   `-- labels.toml
|-- good/                   # a repository that satisfies the controls
|   |-- README.md
|   |-- SECURITY.md
|   `-- labels.toml
`-- known_false_pass.toml   # tolerated false PASS results (optional)
```

For each fixture the toolkit:

1. copies the fixture (without `labels.toml`) into a scratch directory;
2. serves platform calls from recorded responses and puts declared stand-in
   tools first on `PATH`, so the run is offline and deterministic;
3. runs the framework's controls with no model (a control waiting for a
   judgment stays `PENDING`, which is not `PASS`);
4. measures every step's raw outcome and every control's final status against
   the labels.

## `labels.toml`

```toml
[fixture]
description = "README contains only TODO"

# Optional recorded platform responses, keyed by API path. $OWNER is the
# framework's owner (default "corpus"), $REPO is the fixture directory name,
# $BRANCH is the framework's branch (default "main").
[fixture.platform."/repos/$OWNER/$REPO/branches/$BRANCH/protection"]
status = 404
error = "HTTP 404: Branch not protected"
body = { message = "Branch not protected" }

# Optional stand-in tools, first on PATH: print stdout, exit with exit_code.
[fixture.tools.zizmor]
stdout = ""
exit_code = 0

[labels."MY-DOC-01"]
expected = "NOT_PASS"
why = "A README that says only TODO does not explain how to use the project."

[labels."MY-LE-03.01"]
expected = "FAIL"
why = "No LICENSE file."
```

`expected` is one of:

| Value | Meaning |
|---|---|
| `PASS` | The fixture clearly satisfies the requirement. |
| `FAIL` | The fixture clearly violates it. |
| `NOT_PASS` | Anything but `PASS` is acceptable: the requirement needs a human judgment, depends on a condition the fixture cannot show, or cannot be measured. |
| `N/A` | The requirement does not apply to the fixture. |

Controls without a label are not measured on that fixture. Label against the
standard's requirement text, not against what your checks do today.

## Writing the gate

Add one test module to your plugin. The baseline gate is a good template:

```python
from pathlib import Path

import pytest

from darnit.testing import CorpusReport, fixture_dirs, gate, load_framework, load_known_false_pass, run_corpus

FRAMEWORK = "my-plugin"
CORPUS_ROOT = Path(__file__).resolve().parent / "corpus"
KNOWN_FALSE_PASS = CORPUS_ROOT / "known_false_pass.toml"


@pytest.fixture(scope="module")
def report() -> CorpusReport:
    return run_corpus(load_framework(FRAMEWORK), CORPUS_ROOT)


def test_no_unexpected_false_pass(report: CorpusReport) -> None:
    unexpected, _stale = gate(report, load_known_false_pass(KNOWN_FALSE_PASS))
    assert not unexpected, "false PASS on the corpus:\n" + "\n".join(v.describe() for v in unexpected)


def test_known_false_pass_list_only_shrinks(report: CorpusReport) -> None:
    _unexpected, stale = gate(report, load_known_false_pass(KNOWN_FALSE_PASS))
    assert not stale, f"remove entries that no longer occur: {stale}"


def test_every_fixture_is_measured(report: CorpusReport) -> None:
    measured = {c.fixture for c in report.controls}
    missing = sorted(p.name for p in fixture_dirs(CORPUS_ROOT) if p.name not in measured)
    assert not missing, f"fixtures with no measured control: {missing}"
```

`load_framework` discovers an installed implementation by entry-point name and
registers its handlers before loading its controls. If your tests use a
framework TOML directly, use `framework_from_toml(path)` instead.

`Framework` also carries the `level`, `owner`, and `branch` used in platform
recordings and the audit, so a plugin can override them:

```python
framework = load_framework("my-plugin", level=1, owner="my-org", branch="trunk")
```

## What a run reports

- **Steps by outcome** — for every step of a labelled control that ran, and
  every raw handler outcome it produced: the times it was observed, the times
  it concluded the control, and the correct and incorrect conclusions against
  the label. A raw `PASS` is correct only on a `PASS` label; a raw `FAIL` or
  `WARN` is correct on `FAIL` or `NOT_PASS`. `INCONCLUSIVE` and `ERROR` are not
  conclusions. A raw `PASS` on a `FAIL` or `NOT_PASS` label is a false `PASS`,
  whether or not the step was allowed to conclude it.
- **Eligible for a PASS promotion** — a step that may not yet conclude `PASS`,
  produced at least one correct `PASS`, and produced no false `PASS` across
  the corpus. A maintainer may then record a `promotion` on the step, with
  `corpus` set to the report's corpus version.
- **Control results** — per fixture and labelled control: the final status,
  the step that concluded it, and a verdict (`correct`, `incorrect`,
  `false_pass`, or `undetermined` when no step concluded).
- **Corpus version** — a SHA-256 digest over every fixture file and label, in
  path order. Record it on a promotion so the evidence is reproducible.

The report is a dataclass; `report.to_dict()` gives a JSON-serializable form.

## The gate

A run fails if any step allowed to conclude `PASS` produces a false `PASS`,
naming the framework, control, step, and fixture. `known_false_pass.toml`
lists tolerated false `PASS` results, each with the task that removes it:

```toml
[[known]]
framework = "my-plugin"
fixture = "empty"
control = "MY-DOC-01"
step = 0
handler = "file_exists"
task = "T123"
why = "the presence step is promoted while the content step lands"
```

An entry that no longer occurs also fails the gate, so the list only shrinks.

## CI

Run the gate with the rest of your test suite:

```bash
uv run pytest tests/my_plugin/corpus/ -v
```

The toolkit runs offline, so it needs no network, credentials, or model keys.
Scrub `GH_TOKEN`, `GITHUB_TOKEN`, `ANTHROPIC_API_KEY`, and `OPENAI_API_KEY`
from the environment; the runner already does this for the audit it invokes.

## Design notes

- **False negatives are cheaper than false positives.** A check that says
  `FAIL` on a good project is a bug report. A check that says `PASS` on a bad
  project is an invisible compliance claim, which is why the gate is defined
  around false `PASS`.
- **A promotion is evidence-backed.** Widening a step's ceiling with
  `promotion` is only accepted when the corpus measured it. The corpus version
  records which fixtures justified it.
- **Fixtures are tiny and text-only.** No binaries (they would change the
  repository's own audit), no `.env` files, no Python files. A fixture is data,
  not a test module.
