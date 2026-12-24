# Handler Authoring Guide

This guide is the shortest path from "I need a new control" to "I have a
working control and a handler I can test." It complements
[`docs/IMPLEMENTATION_GUIDE.md`](./IMPLEMENTATION_GUIDE.md), which covers the
full plugin lifecycle in more detail.

Use this guide when you are:

- adding a new TOML control
- choosing between a built-in pass and a custom Python handler
- testing one control at a time while iterating

## Before You Start

Two current naming details are worth knowing up front:

- The built-in file-presence sieve handler registered in code is
  `file_exists`.
- `file_must_exist` is not a registered handler; older docs and example TOML
  that used it have been updated to `file_exists` (#501).

The current built-in handler names are defined in
`packages/darnit/src/darnit/sieve/builtin_handlers.py`:

- `file_exists`
- `exec`
- `regex`
- `pattern` (alias for `regex`)
- `manual`
- `manual_steps` (same underlying handler as `manual`)

## 1. TOML Control Anatomy

Most controls should start in TOML. A control needs:

- an ID under `[controls."..."]`
- a `name`
- a `description`
- `tags` for filtering and grouping
- one or more `[[controls."...".passes]]` blocks

Here is a complete runnable control using only built-in handlers:

```toml
[metadata]
name = "mini-standard"
display_name = "Mini Standard"
version = "0.1.0"
schema_version = "0.1.0-alpha"
spec_version = "v0"
description = "Minimal framework for local handler authoring"

[controls."MS-DOC-01"]
name = "ReadmeExists"
description = "Project has a README file"
tags = { level = 1, domain = "DOC", documentation = true }

[[controls."MS-DOC-01".passes]]
handler = "file_exists"
files = ["README.md", "README.rst"]

[[controls."MS-DOC-01".passes]]
handler = "manual"
steps = [
    "Open the README and confirm it explains what the project does",
]
```

How this pipeline works:

1. `file_exists` gives a fast deterministic answer for README presence.
2. `manual` is the fallback when automation cannot prove the control.

The audit pipeline stops on the first conclusive result (`PASS` or `FAIL`).

## 2. Built-In Pass Types

### `file_exists`

Use for file or directory presence checks:

```toml
[[controls."MS-DOC-01".passes]]
handler = "file_exists"
files = ["README.md", ".github/workflows"]
```

Notes:

- `files` accepts literal paths and globs.
- A matching directory counts as existing.
- The handler returns evidence like `found_file` and `relative_path`.

### `exec`

Use when you need a command result and want to evaluate it declaratively:

```toml
[[controls."MS-CI-01".passes]]
handler = "exec"
command = ["python", "-c", "import json; print(json.dumps({'enabled': True}))"]
output_format = "json"
expr = "output.json.enabled == true"
```

Useful config keys:

- `command`
- `pass_exit_codes`
- `fail_exit_codes`
- `timeout`
- `env`
- `cwd`
- `output_format = "json"` when you want `output.json` in CEL

#### Shell pipelines report only their last command

`command` runs without a shell. To use a pipe you wrap it in `sh -c`, and then
the exit code that darnit sees is the last command's. If an earlier command
fails, for example because the file it reads is missing, the last command still
runs on empty input, and its exit code decides the step:

```toml
# Wrong: in a repository with no requirements*.txt, cat fails, grep reads
# nothing and exits 1, and the step PASSes.
command = ["sh", "-c", "cat requirements*.txt | grep -v '=='"]
pass_exit_codes = [1]
fail_exit_codes = [0]
```

Check the input before the pipeline, and exit with a code that is in neither
list, so the step is INCONCLUSIVE and a later step decides:

```toml
command = ["sh", "-c", "set -- requirements*.txt; [ -e \"$1\" ] || exit 2; cat \"$@\" | grep -v '=='"]
pass_exit_codes = [1]
fail_exit_codes = [0]
```

`set -o pipefail` does not fix this by itself. Some `sh` implementations, such
as `dash`, reject it, and where it works the failing command can exit with the
same code as the success signal: here `cat` and `grep` both exit 1, so the step
still PASSes. When a check needs no shell, write it as one command or as a
`regex`/`pattern` step instead.

Because the pipeline stops on the first conclusive result, put more expensive
or more contextual passes later only when earlier passes may return
`INCONCLUSIVE`.

### `regex` / `pattern`

Use for content matching in one or more files:

```toml
[[controls."MS-SEC-01".passes]]
handler = "pattern"
files = ["SECURITY.md", ".github/SECURITY.md"]
pattern.patterns.reporting = "(?i)report"
pattern.patterns.contact = "(?i)(email|contact)"
min_matches = 1
```

Notes:

- `pattern` is an alias for `regex`.
- The handler returns evidence about matched files and patterns.
- Pair it with `expr` when you need a more specific pass/fail rule.

### `mcp` and shared tool results

The built-in `mcp` handler can share a successful tool result across controls
in the same audit. Give equivalent calls the same `cache_key`; darnit also
includes the server, tool, and substituted arguments in the cache identity, so
different queries do not collide. Failed calls are not cached. Without a
shared execution context, the handler runs normally without caching.

```toml
[mcp_servers.scorecard]
command = ["scorecard-mcp"]
optional = true
install_hint = "Install the scorecard-mcp executable"

[[controls."MS-SEC-01".passes]]
handler = "mcp"
server = "scorecard"
tool = "get_repo_score"
args = { platform = "github.com", org = "$OWNER", repo = "$REPO" }
cache_key = "scorecard-repository-report"
optional = true
concludes = []
```

`concludes = []` attaches the MCP response as evidence without allowing it to
decide PASS or FAIL. `optional = true` on the pass makes unavailable server or
tool results inconclusive; it is useful for evidence sources that should not
block the normal control checks. An unconfigured server is also inconclusive
for such a pass. Add the allowlist entry to the effective framework or
operator MCP configuration before expecting a result.

### `manual`

Use for the last mile when the framework can gather clues but not certainty:

```toml
[[controls."MS-SEC-01".passes]]
handler = "manual"
steps = [
    "Review SECURITY.md for a reporting channel",
    "Confirm the guidance is still current",
]
```

## 3. CEL Expression Basics

CEL expressions let you override a handler verdict based on its evidence. The
orchestrator applies `expr` after a handler returns `PASS` or `FAIL`.

- CEL `true` turns the result into `PASS`.
- CEL `false` turns the result into `INCONCLUSIVE`, so later passes can still run.
- CEL evaluation errors fall back to the handler's original verdict.

For the full per-handler variable reference (`exec`, `file_exists`,
`regex`, `mcp`), the two custom functions (`file_exists`, `json_path`),
and copy-pasteable patterns, see [`docs/CEL_CONTEXT.md`](./CEL_CONTEXT.md).

Quick summary of the most common variables:

- `output.stdout`, `output.stderr`, `output.exit_code` -- populated by `exec`
- `output.json` -- populated by `exec` only when `output_format = "json"`
- `output.relative_path`, `output.found_file` -- populated by `file_exists`
- `output.files_checked` (int), `output.patterns_checked`, `output.any_match`, `output.results` -- populated by the `regex` / `pattern` match path
- `output.exclude_globs`, `output.files_found`, `output.found_files` -- populated by the `regex` handler's `exclude_globs` path
- `result.*` -- top-level binding for `handler = "mcp"` (JSON of the tool result)
- `project.*`, `repo.*`, `context.*` are **NOT bound** in the `expr` path most controls use; put project-scoped skips on the control's `when` field instead. See [`CEL_CONTEXT.md`](./CEL_CONTEXT.md) for details.

Custom helper functions available to CEL:

- `file_exists("PATH")` -- returns `bool`, false if repo path is unavailable
- `json_path(OBJECT, "JMESPATH_EXPRESSION")` -- JMESPath extractor

Examples:

```toml
expr = "output.exit_code == 0"
expr = "output.json.has_pyproject == true"
expr = "file_exists('SECURITY.md')"
expr = "json_path(output.json, 'checks.score') >= 7"
```

A practical pattern is:

1. use `exec` or `pattern` to gather evidence
2. inspect that evidence in JSON output
3. tighten the pass/fail condition with `expr`

## 4. Writing a Custom Python Handler

Use a custom handler when built-in passes are not expressive enough. A sieve
handler is a plain Python function with this signature:

```python
from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
)


def readme_description_handler(
    config: dict,
    context: HandlerContext,
) -> HandlerResult:
    ...
```

A complete version of that handler:

```python
import os
import re

from darnit.sieve.handler_registry import (
    HandlerContext,
    HandlerResult,
    HandlerResultStatus,
)


def readme_description_handler(
    config: dict,
    context: HandlerContext,
) -> HandlerResult:
    readme_names = config.get(
        "readme_names",
        ["README.md", "README", "README.rst", "README.txt"],
    )

    for name in readme_names:
        filepath = os.path.join(context.local_path, name)
        if not os.path.exists(filepath):
            continue

        try:
            with open(filepath, encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except OSError:
            continue

        lines = content.strip().splitlines()
        non_title_lines = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("#") or stripped == "" or re.match(r"^[=\\-]+$", stripped):
                continue
            non_title_lines.append(stripped)

        body_text = " ".join(non_title_lines)
        if len(body_text) > 20:
            return HandlerResult(
                status=HandlerResultStatus.PASS,
                message=f"README ({name}) contains a description ({len(body_text)} chars)",
                evidence={"file": name, "body_length": len(body_text)},
            )

        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"README ({name}) exists but has no substantive description",
            evidence={"file": name, "body_length": len(body_text)},
        )

    return HandlerResult(
        status=HandlerResultStatus.FAIL,
        message="No README file found",
    )
```

Guidelines for custom handlers:

- Read all handler-specific values from `config`.
- Read repository state from `context.local_path`.
- Return `PASS`, `FAIL`, `WARN`, `INCONCLUSIVE`, or `ERROR` explicitly.
- Put data that later passes may need into `evidence`.
- Keep messages short and specific enough for audit output.

See [Section 8](#8-how-control-results-are-concluded) for what each outcome does to a control result and when `WARN`, `INCONCLUSIVE`, and `ERROR` differ.

## 5. Registering a Custom Handler

Custom sieve handlers are registered with the `SieveHandlerRegistry` in your
implementation's `register_handlers()` method, the protocol hook the framework
calls before it loads or audits your framework (framework-design.md 6.4):

```python
def register_handlers(self) -> None:
    from darnit.sieve.handler_registry import get_sieve_handler_registry
    from . import handlers

    registry = get_sieve_handler_registry()
    registry.set_plugin_context(self.name)

    registry.register(
        "readme_description",
        phase="deterministic",
        handler_fn=handlers.readme_description_handler,
        description="Check README has substantive content",
        ceiling={"fail"},
    )

    registry.set_plugin_context(None)
```

`ceiling` is the most a step type may conclude. Without it, results are evidence
only (unless a TOML step records a `promotion`), and a control that nothing else
concludes ends as WARN. Steps that decide from file presence or text register
`{"fail"}` (framework-design.md 3.0.1). Register `{"pass", "fail"}` only when the
step measures the whole requirement, such as a platform API call. See
[Section 8.2](#82-step-ceilings-existence--true-concludes-and-earning-a-promotion)
for how ceilings interact with `existence`, `concludes`, and corpus promotions.

The README check above reads text, so it can fail a control but not pass it. A README
that looks fine goes on to the `manual` step.

Then wire the handler into TOML:

```toml
[controls."MS-DOC-02"]
name = "ReadmeHasDescription"
description = "README contains a meaningful project description"
tags = { level = 1, domain = "DOC", documentation = true }

[[controls."MS-DOC-02".passes]]
handler = "readme_description"
readme_names = ["README.md", "README.rst"]

[[controls."MS-DOC-02".passes]]
handler = "manual"
steps = [
    "Confirm the README body describes the project purpose and usage",
]
```

`register_handlers()` registers both kinds of handler: sieve step types for
`[[controls."...".passes]]` (in `get_sieve_handler_registry()`) and MCP tool
handlers for `[mcp.tools.*]` (in `darnit.core.handlers.get_handler_registry()`).
A method named `register_sieve_handlers()` is still called for compatibility
with older plugins, but new plugins should not use it. Registering at module
import works, but the framework cannot see it, and a registry reset loses the
handlers.

## 6. Testing One Control at a Time

For TOML-only or built-in-handler controls, the fastest feedback loop is the
CLI:

```bash
uv run darnit audit \
  --framework /path/to/mini-standard.toml \
  --include MS-DOC-01 \
  /path/to/repo
```

That keeps the run focused on one control while you tune `files`, `command`,
or `expr`.

For custom sieve handlers, use a direct Python test in addition to CLI coverage.
That catches bugs faster and avoids depending on unrelated controls:

```python
from pathlib import Path

from darnit.sieve.handler_registry import HandlerContext, HandlerResultStatus
from your_package.handlers import readme_description_handler


def test_readme_description_handler(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Example\\n\\nThis project does useful work.\\n")

    result = readme_description_handler(
        {"readme_names": ["README.md"]},
        HandlerContext(local_path=str(tmp_path), control_id="MS-DOC-02"),
    )

    assert result.status == HandlerResultStatus.PASS
    assert result.evidence["file"] == "README.md"
```

Recommended testing workflow:

1. Start with `uv run darnit audit --include ...` for the TOML shape.
2. Add a focused pytest for any custom sieve handler.
3. Only then fold the new control into a larger framework audit.

## 7. Complete Example: Add a New Control

Here is a practical end-to-end sequence for adding a README-quality control:

1. Add the control to your framework TOML.

```toml
[controls."MS-DOC-02"]
name = "ReadmeHasDescription"
description = "README contains a meaningful project description"
tags = { level = 1, domain = "DOC", documentation = true }

[[controls."MS-DOC-02".passes]]
handler = "readme_description"
readme_names = ["README.md", "README.rst"]

[[controls."MS-DOC-02".passes]]
handler = "manual"
steps = ["Confirm the README body explains the project"]
```

2. Add the handler function to `src/<your_package>/handlers.py`.

3. Register it in `register_handlers()`.

4. Test the handler directly with pytest.

5. Run a single-control audit while iterating:

```bash
uv run darnit audit \
  --framework /path/to/your-framework.toml \
  --include MS-DOC-02 \
  /path/to/repo
```

If you can express the control with `file_exists`, `exec`, `pattern`, and
`manual`, stay in TOML. Reach for Python only when the control genuinely needs
custom logic.

## 8. How Control Results Are Concluded

Control evaluation rules in this section follow
[`docs/architecture/framework-design.md`](architecture/framework-design.md)
(sections 3.0, 5.1.1, 5.2, 5.5, 7.4, 7.9, and 11.2).

### 8.1 Handler Outcomes vs. Control Statuses

A sieve handler returns one of five `HandlerResultStatus` values (`PASS`, `FAIL`,
`WARN`, `INCONCLUSIVE`, `ERROR`). A control's final audit status is one of six
outcomes (`PASS`, `FAIL`, `WARN`, `ERROR`, `N/A`, `PENDING`). `INCONCLUSIVE` is a
handler outcome only; it is never the final status of a control.

| Handler status | Meaning | Effect on control |
|---|---|---|
| `PASS` | Handler positively verified compliance | Concludes `PASS` (`authority = "dispositive"`) if `"pass"` is in the step's effective set; otherwise recorded as evidence (`authority = "suggestive"`) and the pipeline continues |
| `FAIL` | Handler positively verified non-compliance | Concludes `FAIL` (`authority = "dispositive"`) if `"fail"` is in the step's effective set; otherwise recorded as evidence and the pipeline continues |
| `WARN` | Handler examined the evidence and determined it is insufficient to pass | Concludes `WARN` (`authority = "dispositive"`) only if `"fail"` is in the step's effective set; otherwise evidence only |
| `INCONCLUSIVE` | Handler determined nothing (incomplete signal, unsupported input) | Never concludes; pipeline moves to the next step |
| `ERROR` | Measurement broke (missing tool, auth failure, timeout, bad exit, crash) | Never treated as `FAIL`; pipeline continues so a later fallback step can still conclude. Ends `ERROR` with the first error's `class` and `cause` if nothing concludes |

How to pick between `WARN`, `INCONCLUSIVE`, and `ERROR`:

- A control ends `WARN` in two cases: either a step whose effective set includes `"fail"` returned `HandlerResultStatus.WARN` (`authority = "dispositive"`), or every step was `INCONCLUSIVE` / evidence-only and none errored (`authority = "suggestive"`, `concluded_by = "none"`). For compliance (`calculate_compliance`), `WARN` counts as non-compliant like `FAIL`, `ERROR`, and `PENDING`.
- Do not return `WARN` to mean "I am unsure". `WARN` means the handler read the evidence and found a gap (for example, direct dependencies are pinned while transitive dependencies float). When the handler could not tell, return `INCONCLUSIVE`.
- On every `ERROR`, set `error_class` to one of the constants in `darnit.core.error_class.ErrorClass` (`network`, `auth`, `timeout`, `rate_limit`, `not_found`, `crashed`, `missing_tool`, `unavailable`, `evaluation`, `usage`, `unexpected_exit`). Leave `error_class=None` on every clean `PASS`, `FAIL`, `WARN`, and `INCONCLUSIVE` result.

#### Worked example: returning the five outcomes

```python
from pathlib import Path
import shutil
import subprocess

from darnit.sieve.handler_registry import HandlerContext, HandlerResult, HandlerResultStatus


def lockfile_pins_handler(config: dict, context: HandlerContext) -> HandlerResult:
    repo = Path(context.local_path)
    lockfile = repo / "uv.lock"
    req_file = repo / "requirements.txt"

    if not lockfile.exists() and not req_file.exists():
        # Repo may use a non-Python ecosystem; let another step check.
        return HandlerResult(
            status=HandlerResultStatus.INCONCLUSIVE,
            message="No Python dependency files found",
        )

    if lockfile.exists():
        if not shutil.which("uv"):
            return HandlerResult(
                status=HandlerResultStatus.ERROR,
                message="uv executable is required to verify uv.lock",
                error_class="missing_tool",
            )
        proc = subprocess.run(
            ["uv", "lock", "--check"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return HandlerResult(
                status=HandlerResultStatus.FAIL,
                message="uv.lock is out of date with pyproject.toml",
            )
        # Under ceiling={"fail"}, PASS is recorded as evidence unless promoted.
        return HandlerResult(
            status=HandlerResultStatus.PASS,
            message="Full dependency graph locked in uv.lock",
            evidence={"lockfile": "uv.lock"},
        )

    lines = [
        line.strip()
        for line in req_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if any("==" not in line for line in lines):
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message="Unpinned requirement found in requirements.txt",
        )

    return HandlerResult(
        status=HandlerResultStatus.WARN,
        message="Direct dependencies pinned in requirements.txt, but no transitive lockfile is present",
        evidence={"manifest": "requirements.txt"},
    )
```

If `lockfile_pins` is registered with `ceiling={"fail"}`, returning `ERROR` lets a later fallback step try before ending `ERROR`; returning `INCONCLUSIVE` hands off and falls through to `WARN` (`concluded_by = "none"`) if nothing later concludes; returning `WARN` or `FAIL` concludes the control right away; and returning `PASS` records `lockfile = "uv.lock"` in evidence so subsequent steps see it.

---

### 8.2 Step Ceilings, `existence = true`, `concludes`, and Earning a `promotion`

Each step has a registered ceiling showing the maximum outcomes it may conclude:

- `{}`: evidence only (`manual`, `manual_steps`, `llm_eval`, `llm_extract`, and custom handlers registered without `ceiling`).
- `{"fail"}`: may conclude `FAIL` and `WARN`; `PASS` stays evidence only (`file_exists`, `pattern`, `regex`, and most file/text inspection handlers).
- `{"pass", "fail"}`: may conclude `PASS`, `FAIL`, and `WARN` (`exec`, `gh_api`, `mcp`, cryptographic verifiers, and full platform API checks).

Three TOML step fields control that effective set:

- `concludes` narrows a step's ceiling (for example, `concludes = ["pass"]` when a missing API resource does not prove failure, or `concludes = []` to turn an `exec` step into evidence only). Asking for an outcome outside the step's ceiling without a `promotion` fails config loading.
- `existence = true` is valid on `file_exists`, `pattern`, and `regex` steps and raises their ceiling from `{"fail"}` to `{"pass", "fail"}`. Use it only when the control requires nothing beyond the file or pattern existing (such as `LICENSE`), never when file contents or quality matter.
- `promotion` lets a step conclude `PASS` above its registered ceiling once backed by an adversarial fixture corpus (`promotion = { outcome = "pass", corpus = "<corpus-version>", note = "<why>" }`).

To earn a `promotion`:

1. Add small, text-only fixture repositories to the framework's adversarial corpus (for example `tests/darnit_baseline/corpus/` or `tests/darnit_amber/corpus/`), each with a `labels.toml` marking controls `PASS`, `FAIL`, `NOT_PASS`, or `N/A` against the upstream requirement text (plus any `[fixture.platform.*]`, `[fixture.tools.*]`, or `[fixture.plugin]` test recordings).
2. Run the corpus report (`uv run python scripts/corpus_report.py --format markdown`) and gate (`uv run pytest tests/darnit_baseline/corpus/ -v`). A step is marked `eligible_for_promotion` only when it produces at least one correct raw `PASS` on a `PASS`-labeled fixture and zero raw false `PASS` outcomes across all `FAIL` and `NOT_PASS` fixtures.
3. Copy the corpus version digest reported by the runner into `promotion.corpus` and explain the scope in `promotion.note`. Ongoing corpus runs fail CI if a promoted step ever produces a false `PASS`.

#### Worked example: `existence`, `concludes`, and `promotion`

```toml
# 1. File existence IS the requirement -> existence = true raises ceiling to {"pass", "fail"}
[controls."MS-LIC-01"]
name = "LicensePresent"
description = "Repository must include a license file"
tags = { level = 1, domain = "LE" }

[[controls."MS-LIC-01".passes]]
handler = "file_exists"
files = ["LICENSE", "LICENSE.md"]
existence = true

# 2. Platform API lookup: positive match proves compliance, 404 does not prove failure
[controls."MS-REL-02"]
name = "LicenseDetectedOnPlatform"
description = "GitHub detects an SPDX license for generated release archives"
tags = { level = 1, domain = "LE" }

[[controls."MS-REL-02".passes]]
handler = "gh_api"
endpoint = "/repos/$OWNER/$REPO/license"
expr = 'type(response.body.license) == map && response.body.license.spdx_id != "NOASSERTION"'
concludes = ["pass"]

[[controls."MS-REL-02".passes]]
handler = "manual"
steps = ["Verify the release archives include the project license file"]

# 3. Text pattern step promoted after 0 false PASS across an adversarial corpus
[controls."MS-VM-01"]
name = "SecurityReportingChannel"
description = "SECURITY.md must name a reporting contact"
tags = { level = 1, domain = "VM" }

[[controls."MS-VM-01".passes]]
handler = "pattern"
files = ["SECURITY.md", ".github/SECURITY.md"]
pattern.patterns.contact = "(?i)(security@|report)"
min_matches = 1
promotion = { outcome = "pass", corpus = "a1b2c3d4e5f6", note = "0 false PASS across adversarial security policy corpus" }

[[controls."MS-VM-01".passes]]
handler = "manual"
steps = ["Review SECURITY.md to confirm a clear vulnerability reporting contact is listed"]
```

---

### 8.3 Why Empty Scans Are Not `PASS` or `N/A`

When a scanner inspects zero files or reports zero findings, it proves only that no violation was observed. It does not prove compliance (`PASS`), because target files may live in an unscanned path or format, and it does not prove the control is irrelevant (`N/A`). Returning `PASS` from an empty scan creates false passes; returning `"N/A"` hides unverified repositories.

Handle empty or zero-finding scans like this:

- Missing binary or broken invocation: return `HandlerResultStatus.ERROR` with `error_class="missing_tool"` (or `"unexpected_exit"`, `"timeout"`, etc.).
- Nothing scannable exists and the control cannot pass without scannable input: register `ceiling={"fail"}` and return `HandlerResultStatus.WARN` (for example, `github_workflows_present` returning `WARN` when `.github/workflows/` has no YAML files and no `action.yml` exists).
- Zero findings is only partial signal: register `ceiling={"fail"}` and return `INCONCLUSIVE` on zero findings (or return `PASS` as evidence only under `ceiling={"fail"}`) so the pipeline moves on to later checks or falls through to suggestive `WARN`. Add `promotion` only after an adversarial corpus establishes zero false `PASS`.

#### Worked example: workflow scanner handling an empty directory

```python
from pathlib import Path
import json
import shutil
import subprocess

from darnit.sieve.handler_registry import HandlerContext, HandlerResult, HandlerResultStatus


def workflow_linter_handler(config: dict, context: HandlerContext) -> HandlerResult:
    repo = Path(context.local_path)
    workflows = list((repo / ".github" / "workflows").glob("*.yml")) + list(
        (repo / ".github" / "workflows").glob("*.yaml")
    )

    if not workflows:
        # Empty scan is NOT PASS or N/A: with ceiling={"fail"}, WARN flags missing scope.
        return HandlerResult(
            status=HandlerResultStatus.WARN,
            message="No GitHub Actions workflow files found under .github/workflows/",
        )

    if not shutil.which("zizmor"):
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="zizmor executable not found on PATH",
            error_class="missing_tool",
        )

    try:
        proc = subprocess.run(
            ["zizmor", "--format", "json", *[str(p) for p in workflows]],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message="zizmor timed out after 30s",
            error_class="timeout",
        )

    try:
        findings = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=f"zizmor exited {proc.returncode} with non-JSON output",
            error_class="unexpected_exit",
        )

    if proc.returncode != 0 and not findings:
        return HandlerResult(
            status=HandlerResultStatus.ERROR,
            message=f"zizmor failed with exit code {proc.returncode}",
            error_class="unexpected_exit",
        )
    if findings:
        return HandlerResult(
            status=HandlerResultStatus.FAIL,
            message=f"zizmor reported {len(findings)} workflow security finding(s)",
            evidence={"finding_count": len(findings)},
        )

    # Zero findings is treated as INCONCLUSIVE (or evidence-only PASS under ceiling={"fail"})
    # unless a corpus promotion explicitly permits concluding PASS.
    return HandlerResult(
        status=HandlerResultStatus.INCONCLUSIVE,
        message=f"Scanned {len(workflows)} workflow file(s) with zero findings",
        evidence={"scanned_workflows": len(workflows)},
    )
```

---

### 8.4 Making a Control `N/A` with Context Detection and `when`

Handlers never return `N/A`. A control becomes `N/A` in only two ways: a `when` clause on `[controls."..."]` evaluates to `false`, or the operator holds an honored not-applicable claim.

To gate a control on repository characteristics:

1. Declare `[context.<key>]` with `type`, `prompt`, `affects`, and `auto_detect`. Set `auto_detect = true` only for objective, machine-checkable traits (such as `has_releases` or `ci_provider`). Leave `auto_detect = false` for judgment questions so a candidate value is proposed to a person rather than silently used.
2. Add `detect = [...]` entries to infer values. A `value_if_fail` fallback applies only when a check ran to completion and answered negatively (for instance, `gh release list` exits `0` with empty stdout). A broken check (non-zero exit, missing tool, network failure) produces no value and leaves the key `unknown`.
3. Add `when = { ... }` on `[controls."..."]`. Multiple keys are AND-ed; values can be booleans (`true`), strings (`"github"`), or lists (`["github", "gitlab"]`, matched by membership).
4. Remember that `when` fails open: if a key is absent, `unknown`, or only an unconfirmed `candidate`, the control still runs rather than becoming `N/A`.

#### Worked example: context detection paired with `when`

```toml
[context.has_releases]
type = "boolean"
prompt = "Does this project make official releases?"
affects = ["MS-REL-01"]
auto_detect = true
detect = [
    { handler = "file_exists", files = [".github/workflows/release*"], value_if_pass = true },
    { handler = "exec", command = ["git", "tag", "--list", "v*"], pass_exit_codes = [0], expr = 'output.stdout != ""', value_if_pass = true },
    # Only an empty exit-0 platform response sets false; a failed gh call leaves has_releases unknown.
    { handler = "exec", command = ["gh", "release", "list", "--repo", "$OWNER/$REPO", "--limit", "1"], pass_exit_codes = [0], expr = 'output.stdout != ""', value_if_pass = true, value_if_fail = false },
]

[controls."MS-REL-01"]
name = "SignedReleases"
description = "Published releases must include signatures"
tags = { level = 2, domain = "BR" }
when = { has_releases = true }

[[controls."MS-REL-01".passes]]
handler = "gh_api"
endpoint = "/repos/$OWNER/$REPO/releases/latest"
expr = 'response.body.assets.exists(a, a.name.endsWith(".sig") || a.name.endsWith(".asc"))'
```

If `has_releases` concludes `false` (or is confirmed `false`), `MS-REL-01` is reported `N/A`. If `gh` is unavailable offline and `has_releases` stays `unknown`, `MS-REL-01` runs normally.

---

### 8.5 Producing Artifacts Without Writing During Audits

Audits (`run_sieve_audit`, MCP audit tools, CLI `audit`), `get_pending_data`, report rendering, and remediation `plan` previews never create, modify, or delete files in the audited repository. Even locator auto-`on_pass` updates only return `proposed_project_update` in evidence during an audit instead of writing `.project/`.

When a plugin produces an artifact (such as a CBOM, SBOM, attestation, or threat model):

- Keep all `[[controls."...".passes]]` handlers strictly read-only (use `darnit.core.repo_files.read_repository_text` or `open_in_repository`).
- Expose artifact creation through a dedicated `[mcp.tools.<name>]` tool (or CLI subcommand) taking an explicit `output_path: str | None = None`.
- When `output_path` is `None`, return the generated artifact in memory without touching disk. When `output_path` is provided for a file in the repository, validate it with `darnit.core.repo_files.resolve_in_repository` before writing so `..` segments or symlinks cannot escape the repository root.
- If the artifact is generated to fix a failed control during remediation, register a remediation handler with `supports_plan=True` returning `FileChange` entries instead of writing from a verification pass.

#### Worked example: dedicated artifact tool with `output_path`

```python
import json
from pathlib import Path

from darnit.core.handlers import get_handler_registry
from darnit.core.repo_files import OutsideRepositoryError, resolve_in_repository


def generate_cbom(local_path: str = ".", output_path: str | None = None) -> str:
    """Build a Cryptography Bill of Materials; write to disk only when output_path is given."""
    repo = Path(local_path).resolve()
    cbom_payload = json.dumps({"repo": repo.name, "algorithms": []}, indent=2)

    if output_path is not None:
        try:
            target = resolve_in_repository(repo, output_path)
        except OutsideRepositoryError as exc:
            return f"Error: CBOM not written: {exc}"
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(cbom_payload + "\n", encoding="utf-8")
        return f"Wrote CBOM to {target}"

    return cbom_payload


def register_artifact_tool(plugin_name: str) -> None:
    registry = get_handler_registry()
    registry.set_plugin_context(plugin_name)
    registry.register_handler("generate_cbom", generate_cbom)
    registry.set_plugin_context(None)
```

Wire the tool alongside read-only verification passes in TOML:

```toml
[mcp.tools.generate_cbom]
handler = "generate_cbom"
description = "Generate a CBOM for the repository; writes only when output_path is passed"

[controls."MS-CR-01"]
name = "CryptographyInventory"
description = "Maintain a current inventory of cryptographic algorithms"
tags = { level = 2, domain = "SA" }

# Audit pass reads existing inventory only; it never runs generate_cbom to write files.
[[controls."MS-CR-01".passes]]
handler = "file_exists"
files = ["cbom.json", "docs/cbom.json"]
```

## Reference Files

These files are the best companions while authoring handlers:

- `docs/IMPLEMENTATION_GUIDE.md`
- `CLAUDE.md` sections `Sieve Pattern` and `TOML Schema Features`
- `packages/darnit-hello/` -- the minimal plugin template
- `packages/darnit-amber/src/darnit_amber/handlers.py` and
  `implementation.py` -- a real plugin's custom step types and their
  registration in `register_handlers()`
- `packages/darnit-gittuf/src/darnit_gittuf/handlers.py` and `implementation.py`
- `packages/darnit/src/darnit/sieve/builtin_handlers.py`
- `packages/darnit/src/darnit/sieve/handler_registry.py`
