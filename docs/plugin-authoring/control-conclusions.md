# How a Control's Result Is Concluded

When a plugin runs an audit, each step in a control's `[[passes]]` array returns a handler outcome, and the sieve orchestrator decides whether that outcome concludes the control or becomes evidence for later steps. This guide explains those rules for plugin authors, with one worked example for each pattern.

For the full normative specification, see [`docs/architecture/framework-design.md`](../architecture/framework-design.md) (sections 3.0, 3.0.1, 3.0.2, 5.1.1, 5.5, 7.4, 7.9, and 11.2).

## Summary of Rules

| Rule | What it means for your plugin |
|---|---|
| Five handler outcomes | Return `PASS`, `FAIL`, `WARN`, `INCONCLUSIVE`, or `ERROR`. `WARN` means "determined, and not enough" — never return `WARN` for "I am unsure". |
| Step ceilings | Presence and pattern steps conclude at most `FAIL` (`{"fail"}`) unless `existence = true` or a corpus-backed `promotion` is recorded. Unregistered-ceiling plugin handlers conclude nothing (`{}`). |
| Empty scans | Finding zero matches is absence of evidence, not `PASS` and not `N/A`. Pass evidence forward with `INCONCLUSIVE`, warn if prerequisites are missing, or earn a `promotion`. |
| `N/A` controls | Handlers never return `N/A`. Controls become `N/A` from `when` clauses on project context (detected `auto_detect = true` keys or confirmed keys) or honored `not_applicable` claims. |
| Read-only audits | Audits write nothing to the audited repository. Export reports, CBOMs, or attestations through an explicit MCP tool or CLI command with an explicit output path. |

---

## 1. The Five Outcomes and When a Control Ends `WARN`

Every sieve handler returns a `HandlerResult` whose `status` is one of the five `HandlerResultStatus` values:

| Handler outcome | Meaning | Concludes the control? |
|---|---|---|
| `PASS` | The handler verified that the requirement is met. | Yes (`PASS`, `authority = "dispositive"`), **only** when `"pass"` is in the step's effective set. Otherwise, its `evidence` is attached and the pipeline continues. |
| `FAIL` | The handler verified that the requirement is not met. | Yes (`FAIL`, `authority = "dispositive"`), **only** when `"fail"` is in the step's effective set. Otherwise, its `evidence` is attached and the pipeline continues. |
| `WARN` | The handler read the evidence, understood it, and determined it is **insufficient to pass**. | Yes (`WARN`, `authority = "dispositive"`), **only** when `"fail"` is in the step's effective set. Preserves the handler's own `message`. |
| `INCONCLUSIVE` | The handler determined nothing, or gathered partial signals for later steps. | Never. Attaches `evidence` and continues to the next step. |
| `ERROR` | The handler could not measure (missing tool, auth failure, rate limit, timeout, evaluation error). | Never concludes (and never becomes `FAIL`). The orchestrator records the first `ERROR` (with `error_class`) and continues; if no later step concludes, the control ends `ERROR` (taking precedence over `WARN` fallthrough or `PENDING`). |

### `WARN` vs. `INCONCLUSIVE`

`WARN` differs from `INCONCLUSIVE` in kind, not in degree:

- **`INCONCLUSIVE`**: "I could not determine the answer; let the next pass try."
- **`WARN`**: "I determined the answer, and the answer is that the evidence is not enough to pass."

Do **not** return `WARN` to mean "I am unsure" or "coverage was incomplete". Because `WARN` concludes under the `"fail"` permission and counts as non-compliant in `calculate_compliance`, returning `WARN` stops the pipeline immediately and prevents later passes (such as `llm_eval` or `manual` context) from running.

### Two ways a control ends `WARN`

1. **Conclusive `WARN`** (`authority = "dispositive"`, `concluded_by = "<handler>"`): A step whose effective set contains `"fail"` returns `HandlerResultStatus.WARN`. The pipeline stops immediately and reports the handler's own message.
2. **Fallthrough `WARN`** (`authority = "suggestive"`, `concluded_by = "none"`): All steps ran, no step concluded, and no step recorded an `ERROR` (and the control did not pause as `PENDING`). The control ends `WARN` carrying the last informative non-manual step message (suffixed with `(evidence only)` if that step returned `PASS`, `FAIL`, or `WARN` outside its effective set), or `"Could not automatically verify - manual verification required"`.

### Worked example: `WARN` vs. `INCONCLUSIVE` in practice

Contrast two handlers registered with `ceiling={"fail"}`:

- **Conclusive `WARN` when there is nothing to audit**: `github_workflows_present_handler` in `packages/darnit-baseline/src/darnit_baseline/github_workflows.py` checks `.github/workflows/` before `zizmor` runs. If no `.yml`/`.yaml` files exist, it has determined there is nothing to audit and returns `WARN` so the control concludes with an actionable message instead of running `zizmor` into exit code 3 (`unexpected_exit`). If workflows *do* exist, it returns `INCONCLUSIVE` with `workflow_files` in `evidence` so `zizmor` runs next.
- **`INCONCLUSIVE` when evidence is partial**: `repro_deps_pinned_handler` in `packages/darnit-amber/src/darnit_amber/handlers.py` inspects `requirements.txt`. When dependencies pin exact versions (`==`) without hashes, transitive dependencies still float — the evidence is partial, so it returns `INCONCLUSIVE` (not `WARN`) so later steps still receive `inspected_file` and `classification` in `evidence`.

```python
from pathlib import Path
from typing import Any

from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
)


def check_workflows_present(
    config: dict[str, Any],
    context: HandlerContext,
) -> HandlerResult:
    workflows_dir = Path(context.local_path) / ".github" / "workflows"
    files = sorted(
        p.name
        for p in (workflows_dir.iterdir() if workflows_dir.is_dir() else [])
        if p.is_file() and p.suffix.lower() in (".yml", ".yaml")
    )

    if not files:
        # Determined: no workflows exist to audit. Under ceiling={"fail"},
        # this concludes the control as WARN with this exact message.
        return HandlerResult(
            status=HandlerResultStatus.WARN,
            message=(
                "No GitHub Actions workflow files were found in .github/workflows/, "
                "so there is nothing to audit."
            ),
            confidence=1.0,
            evidence={"workflows_dir": ".github/workflows", "workflow_files": []},
        )

    # Not conclusive yet: pass discovered files to the scanner step next.
    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message=f"Found {len(files)} workflow file(s) to audit",
        evidence={"workflows_dir": ".github/workflows", "workflow_files": files},
    )
```

---

## 2. Step Ceilings, `existence = true`, `concludes`, and `promotion`

What a step **may conclude** is governed by its effective set, not by whether a handler happened to return `PASS` or `FAIL`:

```text
effective_set = (existence_ceiling if existence else ceiling) ∩ concludes ∪ promoted_outcome
```

Every step type registers a `ceiling` once (with an optional `existence_ceiling`):

| Step type | Ceiling | Existence ceiling | Notes |
|---|---|---|---|
| `file_exists` | `{"fail"}` | `{"pass", "fail"}` | Presence proves absence; `PASS` requires `existence = true` or `promotion`. |
| `regex` / `pattern` | `{"fail"}` | `{"pass", "fail"}` | Text match proves absence on miss (`fail_on_miss = true`); `PASS` requires `existence = true` or `promotion`. |
| `exec`, `gh_api`, `mcp` | `{"pass", "fail"}` | — | Observation steps can conclude either way unless narrowed by `concludes`. |
| `llm_eval`, `llm_extract` | `{}` | — | Never concludes directly; cannot be promoted to `PASS`. |
| `manual`, `manual_steps` | `{}` | — | Always `INCONCLUSIVE`; surfaces checklist steps for reviewers. |
| Custom Python handler | `ceiling=` arg (default `{}`) | Optional `existence_ceiling=` | Omitting `ceiling` makes the step evidence-only. |

### `existence = true` (presence and pattern steps only)

Set `existence = true` **only** when the control's requirement is literally that a file or pattern exists. Framework loading rejects `existence = true` on step types that have no existence ceiling (`exec`, `gh_api`, `mcp`, `llm_eval`, or custom handlers without `existence_ceiling`).

### `concludes` (narrowing a step's ceiling)

Use `concludes` in TOML to narrow what a step may conclude for one control:

- `concludes = []`: evidence-only; any `PASS`/`FAIL`/`WARN` attaches `evidence` and continues.
- `concludes = ["pass"]`: conclude `PASS` when satisfied, but let later steps run if not (for example, `OSPS-BR-02.01` checks GitHub releases via `gh_api` with `concludes = ["pass"]`, because no GitHub release does not prove releases are missing elsewhere).
- `concludes = ["fail"]`: conclude `FAIL`/`WARN` when unmet, keep `PASS` as evidence only.

Declaring `concludes = ["pass"]` on a step whose ceiling does not include `"pass"` (without a `promotion`) **fails at framework load time**.

### How to get a `promotion` (the adversarial fixture corpus)

When a step type has ceiling `{"fail"}` (such as `pattern` or a custom heuristic handler), the only way for it to conclude `PASS` for a non-existence control is a recorded `promotion` backed by an adversarial fixture corpus (`docs/architecture/framework-design.md` sections 3.0.1 and 5.5):

1. **Create adversarial fixtures**: Add small fixture repositories under `tests/<your_plugin>/corpus/<fixture>/` with a `labels.toml` file labelling each control's expected outcome against the upstream requirement (`PASS`, `FAIL`, `NOT_PASS`, or `N/A`). Include edge cases that fool naive checks: empty repos, `TODO` placeholders, comments mentioning keywords, and missing tools. See [`tests/darnit_baseline/corpus/README.md`](../../tests/darnit_baseline/corpus/README.md) for the schema.
2. **Measure the corpus**: Run the corpus report (`uv run python scripts/corpus_report.py --format markdown` for `darnit-baseline`, or invoke `tests/darnit_baseline/corpus/runner.py` against your plugin's framework and corpus directory).
3. **Verify zero false `PASS`es**: The runner marks a step `eligible_for_promotion` only when it produces **at least one true `PASS` and zero false `PASS` results** across the entire corpus.
4. **Record the `promotion` in TOML**: Copy the corpus SHA-256 digest into `promotion.corpus`:

```toml
# 1. Presence without existence = true: missing LICENSE concludes FAIL;
#    present LICENSE is evidence only (an empty or TODO file is not a license).
[[controls."EX-LE-01".passes]]
handler = "file_exists"
files = ["LICENSE", "LICENSE.md", "COPYING"]

# 2. Existence requirement: finding license grant language satisfies the requirement,
#    so existence = true selects {"pass", "fail"} for this pattern step.
[[controls."EX-LE-01".passes]]
handler = "regex"
file = "$FOUND_FILE"
pattern = '(?i)(licensed under|permission is hereby granted|without warranty)'
min_matches = 1
existence = true

# 3. Evidence-only exec step narrowed with concludes = []:
[[controls."EX-BR-01".passes]]
handler = "exec"
command = ["git", "tag", "--list", "v*"]
pass_exit_codes = [0]
expr = 'output.stdout != ""'
concludes = []

# 4. Promoting a ceiling={"fail"} step after zero false PASSes on the corpus:
[[controls."EX-BR-01".passes]]
handler = "pattern"
files = [".github/workflows/release.yml"]
pattern = "sigstore/gh-action-sigstore-python"
promotion = { outcome = "pass", corpus = "<sha256-corpus-digest>", note = "0 false PASS across corpus" }

[[controls."EX-BR-01".passes]]
handler = "manual"
steps = ["Verify releases are signed with an accepted signing workflow"]
```

> **Note**: Model steps (`llm_eval`, `llm_extract`) can never carry a `promotion` — loading rejects any `promotion` on an LLM step.

---

## 3. Why an Empty Scan Is Not a `PASS` or an `N/A`

Scanners (`pattern`/`regex`, `opengrep`, `zizmor`, keyword searches) can only report findings they matched in files they understood. Finding zero matches is **absence of evidence**, not evidence of compliance or non-applicability:

- **Why not `PASS`?** Zero findings can happen because the repository uses an unsupported language, wrapper API, or configuration format, or because the target directory does not exist at all. That is why `pattern`/`regex` has ceiling `{"fail"}` and why custom scanner handlers should register `ceiling={"fail"}` (or `{}`).
- **Why not `N/A`?** Handlers never return `N/A` (`HandlerResultStatus` has no `N/A` member). Zero matches in a crypto or signing scan does not prove the project uses no cryptography or makes no releases.

### What to do instead

| Situation | What the handler returns | Why |
|---|---|---|
| Required scanner binary is missing, timed out, or failed | `ERROR` with `error_class` (for example `"missing_tool"`) | Broken measurement; never conclude `FAIL` or `PASS`. |
| Prerequisite files are absent (nothing to scan) | `WARN` (with `ceiling={"fail"}`) | Determined there is nothing to scan; explain which context key marks the control `N/A`. |
| Scan ran with partial/incomplete coverage (unsupported language, parse errors) | `INCONCLUSIVE` with coverage metadata in `evidence` | Unsure; do **not** return `WARN`. Let later steps or reviewers evaluate coverage. |
| Clean scan with 0 findings and no `promotion` | `INCONCLUSIVE` (or `PASS` as evidence under `ceiling={"fail"}`) with `files_scanned` / `rules_run` in `evidence` | Record what was checked so `llm_eval`, `manual`, or an operator can review, or earn a corpus `promotion`. |
| Control does not apply to this project (no signing, no TLS, no releases) | Detected context key + control `when` clause (Section 4) | `N/A` comes from `when` on project context, not from an empty scan. |

### Worked example: Custom scanner handler with coverage evidence

```python
import shutil
import subprocess
from typing import Any

from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
)


def crypto_scan_handler(
    config: dict[str, Any],
    context: HandlerContext,
) -> HandlerResult:
    """Scan first-party files; register with ceiling={'fail'}."""
    if shutil.which("opengrep") is None:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="opengrep is not installed; cannot scan cryptographic APIs",
            error_class="missing_tool",
        )

    rules_path = config["rules_path"]
    proc = subprocess.run(
        ["opengrep", "--config", rules_path, "--json", context.local_path],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode not in (0, 1):
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=f"opengrep exited {proc.returncode}: {proc.stderr.strip()}",
            error_class="unexpected_exit",
        )

    findings, coverage = _parse_opengrep_output(proc.stdout)
    evidence = {
        "findings": findings,
        "files_scanned": coverage["files_scanned"],
        "languages": coverage["languages"],
    }

    if findings:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"Found {len(findings)} disallowed cryptographic call(s)",
            confidence=1.0,
            evidence=evidence,
        )

    # Zero findings: NOT PASS and NOT N/A. Return INCONCLUSIVE with coverage
    # evidence so later steps (or a corpus-promoted rule) decide the outcome.
    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message=(
            f"No disallowed calls matched across {coverage['files_scanned']} "
            f"scanned file(s) ({', '.join(coverage['languages']) or 'none'})"
        ),
        evidence=evidence,
    )
```

Register it with `ceiling={"fail"}` in `register_handlers()` and pair it with a `manual` fallback in TOML:

```toml
[controls."EX-PQ-01"]
name = "NoDisallowedAlgorithms"
description = "First-party code avoids disallowed classical cryptographic primitives"
tags = { level = 1, domain = "PQ" }
when = { uses_cryptography = true }

[[controls."EX-PQ-01".passes]]
handler = "crypto_scan"
rules_path = "rules/crypto.yaml"

[[controls."EX-PQ-01".passes]]
handler = "manual"
steps = [
    "Review the scanned languages and file count in the audit evidence",
    "Confirm no disallowed cryptographic primitives appear in uncovered code",
]
```

---

## 4. Making a Control `N/A`: Detected Context and `when`

A control becomes `N/A` in only two ways:

1. Its `when` clause evaluates to `false` against usable project context (`docs/architecture/framework-design.md` section 5.1.1).
2. An honored `not_applicable` claim exists for the control in `.project/darnit.yaml` (section 14.3).

### Context key rules you need to know

- **`auto_detect = true` vs. `auto_detect = false`**:
  - `auto_detect = true` marks an **observable** context key. When its `detect` pipeline runs to completion in the current run and meets `[context].auto_accept_confidence`, the value's standing is `concluded` and `when` can mark controls `N/A` automatically without prompting the user.
  - `auto_detect = false` marks a **judgment** key. Detection (`allow_sieve_hints = true`) can propose a `candidate`, which is shown to the user but is **not** usable by `when` until a person confirms it (`confirm_project_data` or interactive prompt).
- **Unknown keys never skip a control**: If a key referenced by `when` is absent or `unknown` (for instance, `detect` could not determine it), the control **runs normally** instead of becoming `N/A`.
- **`value_if_fail` requires a clean negative answer**: In a `detect` pipeline, `value_if_fail = false` only triggers when that step ran to completion and answered negatively (a `FAIL`, or a command whose `expr` evaluated `false`) and no earlier step in `detect` errored or was missing. If `gh release list` fails due to auth or network error, `has_releases` stays `unknown` — never `false`.

### Worked example: `[context.has_releases]` + `when`

This pattern is used by `packages/darnit-baseline/src/darnit_baseline/openssf-baseline.toml` for release-gated controls:

```toml
[context.has_releases]
type = "boolean"
prompt = "Does this project make official releases?"
hint = "Set to true if you publish versioned releases"
no_detect_hint = "No releases, version tags, or release workflows were found. Release controls will be marked N/A if false."
examples = ["true", "false"]
affects = ["EX-REL-01"]
store_as = "build.has_releases"
auto_detect = true
required = false
presentation_hint = "[y/N]"
detect = [
    { handler = "file_exists", files = [".github/workflows/release*"], value_if_pass = true },
    { handler = "file_exists", files = ["CHANGELOG.md", "CHANGELOG"], value_if_pass = true },
    { handler = "exec", command = ["git", "tag", "--list", "v*"], pass_exit_codes = [0], expr = 'output.stdout != ""', value_if_pass = true },
    # Only sets has_releases = false when gh ran cleanly (exit 0) and returned empty output:
    { handler = "exec", command = ["gh", "release", "list", "--repo", "$OWNER/$REPO", "--limit", "1"], pass_exit_codes = [0], expr = 'output.stdout != ""', value_if_pass = true, value_if_fail = false },
]

[controls."EX-REL-01"]
name = "UniqueVersionIdentifiers"
description = "Assign unique version identifiers to each official release"
tags = { level = 2, domain = "REL" }
when = { has_releases = true }
# Optional: reject a project's N/A claim if context detection concludes has_releases = true:
contradicted_by = { context = "has_releases", when_value = true }

[[controls."EX-REL-01".passes]]
handler = "manual"
steps = ["Verify each release uses a unique version identifier"]
```

When `has_releases` concludes `false` (or a person confirms `false`), `EX-REL-01` is reported `N/A` (`Condition not met: has_releases=True`). When `gh` is unavailable and no release files/tags exist, `has_releases` stays `unknown` and `EX-REL-01` runs as usual.

---

## 5. Producing an Artifact Without the Audit Writing

By design (`docs/architecture/framework-design.md` sections 7.9 and 11.2):

- **Audits write nothing**: `run_sieve_audit` (CLI `darnit audit`, MCP `audit_*`), `get_pending_data`, report formatting, and remediation previews (`plan` mode) MUST NOT create, modify, or delete files in the audited repository.
- Even `on_pass.project_update` or `locator.project_path` only records `proposed_project_update` in the audit result's `evidence` rather than modifying `.project/`.

If your plugin produces an artifact — a CycloneDX CBOM, a threat model, an in-toto attestation, or a standalone report:

1. **Expose an explicit MCP tool and/or CLI command** (registered in `register_handlers()` via `darnit.core.handlers.get_handler_registry()`, or `[project.scripts]` in `pyproject.toml`).
2. **Accept an explicit `output_path` (or `output_dir`)**:
   - When `output_path` is `None`, return the generated artifact string/JSON without writing anything to disk.
   - When `output_path` is provided for a repository file, validate that it stays inside the audited repository (`normalize_repo_path` from `darnit.remediation.plan` and `within_repository` from `darnit.core.repo_files` — see `_threat_model_output_path` in `packages/darnit-baseline/src/darnit_baseline/tools.py`) or route writes through the remediation executor / a pluggable store backend ([`docs/plugin-authoring/stores.md`](./stores.md)).
3. **Run the read-only audit internally** via `run_sieve_audit(...)` to collect evidence, then serialize and return or write the artifact.

### Worked example: Explicit artifact export tool (`export_cbom`)

This follows the same pattern as `generate_attestation` and `generate_threat_model` in `packages/darnit-baseline/src/darnit_baseline/tools.py`:

```python
import json
from pathlib import Path

from darnit.core.repo_files import within_repository
from darnit.remediation.plan import normalize_repo_path


def export_cbom(
    owner: str | None = None,
    repo: str | None = None,
    local_path: str = ".",
    output_path: str | None = None,
) -> str:
    """Export a CycloneDX CBOM from a read-only audit without writing during audit.

    If output_path is omitted, returns the serialized JSON and writes nothing.
    """
    from darnit.tools.audit import run_sieve_audit

    repo_root = Path(local_path).resolve()
    if not repo_root.is_dir():
        return f"Error: repository path not found: {repo_root}"

    target_file: Path | None = None
    if output_path is not None:
        try:
            relative = normalize_repo_path(output_path)
        except ValueError as exc:
            return f"Error: invalid output_path: {exc}"
        if not within_repository(repo_root, relative):
            return f"Error: {output_path} resolves outside the repository"
        target_file = repo_root / relative

    # Run the audit read-only and gather inventory evidence from control results.
    results, _summary = run_sieve_audit(
        owner=owner,
        repo=repo,
        local_path=str(repo_root),
        framework_name="my-plugin",
    )
    cbom_payload = _build_cbom_from_results(results)
    serialized = json.dumps(cbom_payload, indent=2)

    if target_file is not None:
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text(serialized, encoding="utf-8")
        return f"CBOM written to {target_file.relative_to(repo_root).as_posix()}"

    return serialized
```

Register the tool in `register_handlers()` and declare it in your framework TOML:

```toml
[mcp.tools.export_cbom]
handler = "export_cbom"
description = "Generate a CycloneDX CBOM from audit evidence (writes only when output_path is given)"
```

---

## See Also

- [`docs/HANDLER_AUTHORING.md`](../HANDLER_AUTHORING.md) — Shortest path from a new control to a testable Python handler
- [`docs/getting-started/implementation-development.md`](../getting-started/implementation-development.md) — TOML controls, context, handlers, and entry points
- [`docs/packaging-plugins.md`](../packaging-plugins.md) — Packaging and distributing third-party plugins
- [`docs/plugin-authoring/stores.md`](./stores.md) — Pluggable `ReportStore` and `AttestationStore` backends
- [`tests/darnit_baseline/corpus/README.md`](../../tests/darnit_baseline/corpus/README.md) — Adversarial fixture corpus format and promotion gate
- [`packages/darnit-hello/`](../../packages/darnit-hello/) — Minimal plugin template

