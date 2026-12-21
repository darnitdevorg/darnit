# Darnit Framework Design Specification

> **Version**: 1.0.0-alpha.40
> **Status**: Authoritative
> **Last Updated**: 2026-12-07

This specification defines the authoritative design of the Darnit framework, including the sieve orchestrator, TOML schema, built-in pass types, remediation actions, and plugin protocol.

---

## 1. Overview

### 1.1 Purpose

Darnit is a pluggable security and compliance auditing framework that:

1. **Orchestrates verification** through a 4-phase sieve pipeline
2. **Defines controls declaratively** via TOML configuration
3. **Supports multiple compliance frameworks** through a plugin architecture
4. **Generates standardized output** in SARIF, JSON, and Markdown formats

### 1.2 Philosophy

| Principle | Description |
|-----------|-------------|
| **Declarative First** | Most controls SHOULD be expressible in TOML without Python code |
| **Progressive Verification** | Sieve model: deterministic → pattern → LLM → manual |
| **Fail to Manual** | When uncertain, always fall back to human verification (WARN) |
| **Plugin-Optional** | Python plugins are an escape hatch for complex logic, not the default |

### 1.3 Architecture Diagram

```
┌─────────────────────────────────────────────────────────────┐
│  DARNIT FRAMEWORK (packages/darnit)                         │
│                                                             │
│  ┌──────────────────┐  ┌─────────────────────────────────┐  │
│  │ Sieve            │  │ TOML Schema                     │  │
│  │ Orchestrator     │  │ - Control structure             │  │
│  │ (4-phase         │  │ - Built-in pass types           │  │
│  │  pipeline)       │  │ - Built-in remediation actions  │  │
│  └──────────────────┘  └─────────────────────────────────┘  │
│                                                             │
│  ┌─────────────────────────────────────────────────────────┐│
│  │ Built-in Capabilities (declarative, no Python)         ││
│  │ - file_exists, exec, gh_api, regex, pattern, template  ││
│  │ - file_create, exec, platform_setting, project_update, ││
│  │   yaml_inject (remediation)                            ││
│  └─────────────────────────────────────────────────────────┘│
│                                                             │
│  ┌─────────────────────────────────────────────────────────┐│
│  │ Plugin Protocol (escape hatch for complex logic)       ││
│  └─────────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────────┘
                         ▲
                         │ validates/executes
                         ▼
┌─────────────────────────────────────────────────────────────┐
│  TOML CONFIG (user/AI-generated, from any source)           │
│  - Control definitions + SARIF metadata                     │
│  - Pass configs using built-in types                        │
│  - Optional Python plugin references (complex cases)        │
└─────────────────────────────────────────────────────────────┘
```

---

## 2. TOML Schema

### 2.1 Root Structure

```toml
[metadata]
name = "framework-name"           # REQUIRED: Framework identifier
display_name = "Framework Name"   # REQUIRED: Human-readable name
version = "0.1.0"                 # REQUIRED: Framework version
schema_version = "0.1.0-alpha"    # REQUIRED: TOML schema version
spec_version = "Spec v1.0"        # OPTIONAL: Upstream spec version
description = "..."               # OPTIONAL: Framework description
url = "https://..."               # OPTIONAL: Spec URL

[templates]
# Reusable templates for remediation

[context]
# Interactive context collection definitions

[controls]
# Control definitions (main content)
```

Each ID in a `[[compose]]` block's `include_controls` list must exist in that block's source framework.
An unknown ID fails framework loading and the error names the source and the missing ID.
Other filters can still narrow a valid selection to zero controls.

A composite also takes the `[templates]` and `[context]` definitions of every source that contributes at least one control, because controls refer to both by name.

- A definition declared by the composite itself SHALL replace the source's, and the replacement SHALL be logged.
- Two sources that define the same name differently SHALL fail framework loading, naming the table and both sources, unless `allow_conflicts = true`, in which case the later `[[compose]]` block wins. Context definitions that differ only in `hint`, `no_detect_hint`, `presentation_hint`, `examples` or `affects` do not conflict.
- A context key's `affects` lists SHALL be combined.
- A source's `file =` template SHALL be read from the source's folder.

Reloading a composite in the same process SHALL pick up changes to its direct and nested source TOMLs and inherited template files, even when the composite's own TOML is unchanged.

### 2.2 Control Definition

Each control is defined under `[controls."CONTROL-ID"]`:

```toml
[controls."OSPS-AC-03.01"]
# REQUIRED fields
name = "PreventDirectCommits"
description = "Prevent direct commits to primary branch"

# OPTIONAL framework-specific fields
level = 1                         # Maturity level (1, 2, 3)
domain = "AC"                     # Domain code
security_severity = 8.0           # CVSS-like severity (0.0-10.0)

# SARIF metadata (used for report generation)
help_md = """
**Remediation:**
1. Go to Repository Settings → Branches
2. Add branch protection rule for main/master
3. Enable 'Require a pull request before merging'
"""
docs_url = "https://baseline.openssf.org/..."

# Flexible tags for filtering
tags = { "branch-protection" = true, "code-review" = true }

# Verification passes (ordered array — see Section 3)
[[controls."OSPS-AC-03.01".passes]]
handler = "exec"
command = ["gh", "api", "/repos/$OWNER/$REPO/branches/$BRANCH/protection"]
pass_exit_codes = [0]
output_format = "json"
expr = 'has(output.json.required_pull_request_reviews)'

[[controls."OSPS-AC-03.01".passes]]
handler = "manual"
steps = ["Verify branch protection in repository settings"]

# Remediation configuration
[controls."OSPS-AC-03.01".remediation]
# See Section 4: Built-in Remediation Actions
```

#### Scenario: Passes defined as ordered array
- **WHEN** a control defines verification passes
- **THEN** they MUST be declared as a TOML array of tables using `[[controls."ID".passes]]`
- **AND** each entry MUST have a `handler` field naming the handler to dispatch to
- **AND** the orchestrator MUST execute passes in declaration order

#### Scenario: Handler field required on each pass
- **WHEN** a pass entry is defined in the `[[passes]]` array
- **THEN** it MUST include a `handler` field with a string value
- **AND** the value MUST match a registered handler name (built-in or plugin-provided)

### 2.3 Schema Requirements

#### Requirement: Control ID Format
- **WHEN** a control is defined
- **THEN** the ID MUST be a quoted string key under `[controls]`
- **AND** the ID SHOULD follow pattern `{PREFIX}-{DOMAIN}-{NUMBER}`

#### Requirement: Minimal Control Definition
- **WHEN** a control is defined
- **THEN** it MUST have `name` and `description` fields
- **AND** it SHOULD have at least one pass defined

#### Requirement: No Unknown Control Keys
- **WHEN** a control declares a key the control schema does not define
- **THEN** loading the framework file MUST fail with an error naming the file, the control, and the key (feature 044; step keys are checked as in section 3.0.3)
- **AND** an operator custom control's unknown key MUST fail loading the operator configuration (section 14)

#### Requirement: SARIF Metadata
- **WHEN** SARIF output is generated
- **THEN** the framework MUST use `help_md`, `docs_url`, and `security_severity` from TOML
- **AND** the framework MUST NOT require a separate rules catalog

#### Requirement: Maturity Level and Domain Single Source of Truth
- **WHEN** a control declares `level`, `domain`, or `security_severity` either as top-level fields or within its `tags` table (e.g. `tags = { level = 1, domain = "AC" }`)
- **THEN** top-level control attributes are canonical; when present in only one place, values are synchronized to both the attribute and `tags`
- **AND** declaring conflicting values between top-level attributes and `tags` (e.g. `level = 1` with `tags = { level = 2 }`) MUST fail loading with an error
- **AND** non-integer `tags.level` values (e.g. `"L1"`, `1.5`, or `true`) MUST fail loading with an error
- **AND** non-integer top-level control levels (including `"1"` and `1.0`) or levels outside the valid maturity range 1-3 (e.g. 0, negative integers, or integers above 3) MUST fail loading with an error
- **AND** controls without a declared maturity level MUST have `level = None`
- **AND** commands grouping or sorting by level (`darnit plan`, `darnit validate`) MUST sort controls with `level = None` last without error (displaying as "No level" in plan, while audit and harness compliance count an unleveled result as L1)

---

## 3. Built-in Pass Types

The sieve orchestrator executes passes in declaration order, dispatching each to its named handler. Execution stops at the first conclusive result. A result is conclusive only when its outcome is in the step's effective set (section 3.0.1): what a step may conclude depends on what it proves about the specific control, not on the kind of step (RFC-0001 September 2026 revision, "Authority is per claim, not per handler").

#### Scenario: Pass execution follows declaration order
- **WHEN** a control has multiple `[[passes]]` entries
- **THEN** the orchestrator MUST execute them in the order they appear in the TOML file
- **AND** the orchestrator MUST stop at the first conclusive result
- **AND** INCONCLUSIVE results, and results whose outcome the step may not conclude, MUST cause the orchestrator to continue to the next pass

### 3.0 Handler Outcomes

A handler returns one of five outcomes. INCONCLUSIVE and ERROR never conclude; PASS, FAIL, and WARN conclude only when the step may conclude them.

| Outcome | Meaning | Concludes the control? |
|---------|---------|------------------------|
| `PASS` | The control is satisfied. | Yes, when `pass` is in the step's effective set |
| `FAIL` | The control is not satisfied. | Yes, when `fail` is in the step's effective set |
| `WARN` | The handler read the evidence, understood it, and determined it is insufficient to pass. | Yes, when `fail` is in the step's effective set |
| `INCONCLUSIVE` | The handler determined nothing. | No -- the pipeline continues |
| `ERROR` | The handler could not measure (platform or API error, missing tool, evaluation error, CLI usage error). | No -- the error is recorded and the pipeline continues; if no later step concludes, the control ends ERROR with the first recorded cause |

`WARN` differs from `INCONCLUSIVE` in kind, not in degree. INCONCLUSIVE means a later pass may still determine something. WARN means the answer has been determined and the answer is "not enough". A handler MUST NOT return WARN to mean "I am unsure".

A WARN counts as FAIL for compliance calculations (Constitution Principle II), which is why a WARN concludes under the same permission as FAIL. A WARN carries the handler's own message; it MUST NOT be replaced by a generic string.

#### Scenario: A handler concludes WARN
- **WHEN** a handler returns WARN and `fail` is in the step's effective set
- **THEN** the orchestrator MUST conclude the control as WARN
- **AND** the resulting message MUST be the handler's own message
- **AND** the pass history MUST record the pass outcome as WARN, not INCONCLUSIVE

#### Scenario: A WARN the step may not conclude
- **WHEN** a handler returns WARN and `fail` is not in the step's effective set
- **THEN** the orchestrator MUST NOT conclude the control
- **AND** it MUST attach evidence and continue, or terminate INCONCLUSIVE if this was the last step

#### Scenario: All passes inconclusive falls through to WARN
- **WHEN** no pass concludes a control
- **THEN** the control MUST be WARN with authority `suggestive`
- **AND** the result message MUST carry the last informative step message (annotated with `(evidence only)` when the step ran as evidence only)
- **AND** when no informative step ran, it MUST report `Could not automatically verify - manual verification required`

### 3.0.1 Step Ceilings and Declarations

Every step type registers a **ceiling**: the set of outcomes (`pass`, `fail`) it can at most conclude. Presence and pattern step types also register an **existence ceiling**, used when a step declares that its control's requirement is literally about existence.

| Step type | Ceiling | Existence ceiling |
|-----------|---------|-------------------|
| `file_exists` | `{fail}` | `{pass, fail}` |
| `regex` / `pattern` | `{fail}` | `{pass, fail}` |
| `exec` | `{pass, fail}` | -- |
| `gh_api` | `{pass, fail}` | -- |
| `mcp` | `{pass, fail}` | -- |
| `llm_eval`, `llm_extract` | `{}` | -- |
| `manual`, `manual_steps` | `{}` | -- |
| remediation handlers (`file_create`, `platform_setting`, `project_update`, `yaml_inject`, and plugin remediation handlers such as `generate_threat_model`) | `{}` | -- |

A plugin handler registers its ceiling with the handler (`registry.register(..., ceiling={"pass", "fail"})`). A plugin handler that registers no ceiling has the ceiling `{}`: its results are evidence only. A step type that decides from text or file-presence signals registers `{fail}`; the reproducibility framework's five such step types (`repro_deps_pinned`, `repro_build_env_declared`, `repro_hermetic_build`, `repro_provenance_exists`, `repro_bit_for_bit`) do, so they conclude PASS only with a promotion, and their signals reach the control's later steps as evidence (feature 044, section 12). Its sixth, `repro_witness_attestation`, registers `{fail}` for a different reason: the verified Witness attestation of a `darnit-amber run` of the audited commit can show that the run accessed the network, but cannot yet show that it did not. Under the in-toto parsing rules an absent optional list is equivalent to an empty one, and what `monitorLog.network` records depends on the monitor's type and trace policy, so a monitor that does not trace sockets produces the same empty log as a build with no network access. A verified clean trace is therefore evidence, and PASS waits for an allowlist of monitor types backed by real attestations (#553).

**Step fields** (on any `[[controls."ID".passes]]` entry; none are passed to the handler except `fail_on_miss` and `fail_on_status`):

| Field | Type | Description |
|-------|------|-------------|
| `concludes` | `list["pass" \| "fail"]` | Narrows the ceiling for this control. Default: the ceiling. |
| `existence` | `bool` | Presence and pattern steps only. The control's requirement is literally that a file exists (or does not); selects the existence ceiling. |
| `fail_on_miss` | `bool` | Pattern steps only. A pattern miss proves failure (section 3.4). Requires `fail` in the effective set. |
| `fail_on_status` | `list[int]` | `gh_api` steps only. HTTP statuses that prove failure (section 3.8). |
| `promotion` | `{outcome = "pass", corpus = str, note = str}` | Permission to conclude PASS beyond the ceiling, justified by a corpus measurement (section 5.5). |
| `authority` | `str` | Legacy (feature 025). `"suggestive"` is the same as `concludes = []`. `"dispositive"` does not change the effective set and is rejected on a step type whose ceiling is empty. `"asserted"` is rejected: no step type is a human confirmation. |

**Effective set** = (existence ceiling if `existence = true`, else ceiling), intersected with `concludes` when given, union the promoted outcome when a promotion exists.

**Validation** runs when controls are loaded, on every control-loading path (framework-only and effective/merged), after plugin handlers register. It rejects, naming the framework, control, step index, and outcome:

1. `existence` on a step type without an existence ceiling;
2. `fail_on_miss` on a non-pattern step, or without `fail` in the effective set;
3. `fail_on_status` on a step type other than `gh_api`, or without `fail` in the effective set;
4. any `concludes` outcome outside the (existence) ceiling without a promotion for that outcome;
5. a promotion whose outcome is not `pass`, or that lacks `corpus`.

Unknown step keys, unregistered step types, and expression references are checked at the same point (section 3.0.3).

The orchestrator computes the effective set from the registry at dispatch time as well, so a step that escaped validation still cannot conclude an outcome outside its ceiling without a promotion.

#### Scenario: Presence proves only absence
- **WHEN** a `file_exists` step without `existence = true` finds the file
- **THEN** its PASS MUST be recorded as evidence and evaluation MUST continue
- **AND** when it finds no file, its FAIL MUST conclude the control

#### Scenario: Existence requirement
- **WHEN** a `file_exists` step declares `existence = true` and finds the file
- **THEN** it MUST conclude the control PASS

#### Scenario: Widening without a promotion
- **WHEN** a step declares `concludes = ["pass"]` on a step type whose ceiling does not include `pass`, without a promotion
- **THEN** loading the framework configuration MUST fail with an error naming the framework, control, step index, and outcome

#### Scenario: A runtime trace proves only network access
- **WHEN** a `repro_witness_attestation` step reads the verified Witness attestation of a `darnit-amber run` of the audited commit whose runtime-trace `monitorLog.network` records one or more events
- **THEN** its FAIL MUST conclude the control
- **AND** when the verified trace records no network events, the step MUST NOT report PASS; its result MUST be recorded as evidence and evaluation MUST continue
- **AND** an attestation of a run that does not verify, or whose statement does not name the audited commit, MUST NOT be used

### 3.0.2 Step Disposition Table

The disposition applied to each step, by handler outcome and whether the outcome is in the step's effective set:

| Handler outcome | In effective set | Not in effective set, not last | Not in effective set, last step |
|-----------------|------------------|--------------------------------|---------------------------------|
| `ERROR` | RECORD_ERROR_AND_CONTINUE (TERMINATE_ERROR on the last step) | RECORD_ERROR_AND_CONTINUE | TERMINATE_ERROR |
| `PASS` | CONCLUDE_PASS | ATTACH_EVIDENCE_AND_CONTINUE | TERMINATE_INCONCLUSIVE |
| `FAIL` | CONCLUDE_FAIL | ATTACH_EVIDENCE_AND_CONTINUE | TERMINATE_INCONCLUSIVE |
| `WARN` | CONCLUDE_WARN (when `fail` is in the set) | ATTACH_EVIDENCE_AND_CONTINUE | TERMINATE_INCONCLUSIVE |
| `INCONCLUSIVE` | ATTACH_EVIDENCE_AND_CONTINUE | ATTACH_EVIDENCE_AND_CONTINUE | TERMINATE_INCONCLUSIVE |

A step that concludes within its effective set records authority `dispositive` and `concluded_by` = the step's handler name. A control no step concludes, and in which no step erred, is WARN with authority `suggestive` and `concluded_by = "none"`, carrying the evidence gathered.

**Errors.** An ERROR step never concludes the control, and in particular never concludes FAIL. The orchestrator records the first ERROR (its class and cause) and runs the remaining steps. If a later step concludes, its result wins; the earlier error stays in the pass history. If no later step concludes, the control is ERROR with `error = {class, cause}` from the first recorded error (class `evaluation` when the handler named none), `concluded_by` and `resolving_pass_index` naming the step that erred. A recorded ERROR takes precedence over ending WARN and over stopping for a model judgment (`PENDING`, section 5.4): a control with a broken measurement does not wait for a judgment.

`inferred_from` (a control that passes when another control passed) follows the same rule: the inferred PASS is produced only when the source control's PASS was itself concluded (authority `dispositive` or `asserted`), and it records `concluded_by = "inferred_from"`.

The CEL post-step (section 3.7) does not modify a WARN result. Its transition table is defined for PASS and FAIL only; there is no "CEL disagrees with WARN" cell, because WARN already asserts that the evidence is incomplete.

### 3.0.3 Step Registration and Strict Loading

A step type is registered once, with the outcomes it may conclude (3.0.1), the settings it reads, and the names its expression may use (feature 044):

```python
registry.register(
    "my_check",
    phase="deterministic",
    handler_fn=my_check,
    ceiling={"fail"},
    settings=frozenset({"files", "threshold"}),
    expression_names=frozenset({"output", "project"}),
)
```

| Registration field | Default | Meaning |
|--------------------|---------|---------|
| `settings` | `None` | The step keys this step type reads, beyond the common step fields. `None` means not declared, which only a plugin step type may leave: it loads with one warning per step type that its settings are not checked. Every core step type, check and remediation, declares its settings. |
| `expression_names` | `{}` | The top-level names an `expr` on this step type may reference (section 3.7). Empty means the step type does not accept `expr`. |

**Common step fields**, accepted on every step: `handler`, `when`, `use_locator`, `authority`, `existence`, `concludes`, `fail_on_miss`, `fail_on_status`, `promotion` (3.0.1), `description` (documentation only), `expr` (only when the step type declares expression names), and `expr_decides` (only with `expr`, on a step type whose expression the orchestrator evaluates, section 3.7).

**Name collisions.** Core step types register before any plugin. A registration is refused, logged at WARNING naming both registrants, and recorded in the registry's `refused_registrations` when the following apply. `darnit list` shows every refusal; an audit's warnings show those attempted by a plugin of the audited framework or of a framework it composes, since only those change what the audit runs:

1. a plugin registers a name a core step type uses; the core step type is unchanged;
2. a plugin registers a name a different plugin registered; the first registration is unchanged.

The same plugin registering its own name again is allowed. No setting lets a plugin replace a step type: a replacement could widen a ceiling, for example make `manual` conclude PASS.

**Strict loading.** Loading a framework file fails, naming the framework file and control, and for a step the step (`pass[i]:<handler>`) and the offending key or name, when:

1. a step, a verification pass or a remediation handler, has a key that is neither a common step field nor in its step type's declared `settings`;
2. a step names a step type that is not registered;
3. a step has `expr` and its step type declares no expression names, the expression does not compile, or it references a name its step type does not provide (section 3.7), or a step sets `expr_decides` without `expr` or on a step type that evaluates its own expression or accepts none;
4. a `gh_api` step reads a personal record without `evidence_fields`, or an `exec` step runs `gh api` against a personal record (section 3.8).

Unknown control keys fail loading as well (section 2.3). These checks run where 3.0.1's validation runs: on every control-loading path, after plugin step types register. The plugin step types registered for a control are those of the framework being loaded and, for a control a composite takes from another framework (`[[compose]]`, feature 013), those of that source framework. No step is silently skipped. The one exception to rule 2 is a step from operator configuration (a pass override or custom control, section 14.1) that names the step type of a plugin that is not installed: that control loads, and the audit reports it ERROR, class `missing_tool`, with the cause "step type X is not registered".

#### Scenario: A plugin redefines a core step type
- **WHEN** a plugin registers a step type named `manual` with ceiling `{pass}`
- **THEN** the registration MUST be refused and reported at WARNING naming the plugin and core
- **AND** a control whose only step is `manual` MUST NOT conclude PASS

#### Scenario: Two plugins register the same name
- **WHEN** a second plugin registers a step type name another plugin registered
- **THEN** the second registration MUST be refused and reported naming both plugins

#### Scenario: Misspelled step setting
- **WHEN** a step declares `fail_on_mis = true`
- **THEN** loading MUST fail naming the framework file, control, step, and key

#### Scenario: Plugin step type without declared settings
- **WHEN** a framework uses a plugin step type registered without `settings`
- **THEN** it MUST load, with one warning per step type that its settings are not checked

#### Scenario: Unregistered step type
- **WHEN** a framework file names `handler = "file_must_exst"`
- **THEN** loading MUST fail naming the control and the step type

#### Scenario: Operator-supplied control names a missing plugin step type
- **WHEN** an operator custom control names the step type of a plugin that is not installed
- **THEN** the control MUST be reported ERROR, class `missing_tool`, naming the step type

### 3.0.4 Reads Stay Inside the Audited Repository

Every read of a file's content, and every presence check made by a built-in step type or a CEL expression, resolves the path as the operating system does (`realpath`, following every symbolic link in it) and requires the result to lie within the resolved repository root (a common path of the two equal to the root). A path that resolves outside the root is not a file of the repository: its content is never read, it never counts as present, and a step that skips it records the repository entry that leads outside (the shortest prefix of the path that resolves outside, never the target) in its evidence under `skipped_outside_repository`.

The rule applies to every reader of the audited repository during verification, judgment, context detection, and remediation planning: the built-in step types (`file_exists`, `regex`/`pattern`, `llm_eval`, `llm_extract`), the re-gathered content a submitted judgment is checked against (section 3.5), the reading of `.project/` files and of hint files for context candidates (section 7), framework helpers offered to plugins (`darnit.core.utils.read_file`, `file_contains`, `file_exists`), and the in-tree plugins' readers. It is one helper (`darnit.core.repo_files`), the same check the remediation executor applies before it writes (section 15); a plugin that reads repository files uses it too. A symbolic link that resolves inside the repository is followed as usual. Commands run by `exec` steps are external programs; this rule does not govern what they read.

The CEL function `file_exists(path)` (section 3.7) follows the same rule: a path that resolves outside the repository, including a symbolic link inside it whose target is outside, is not an existing file and the function returns false.

#### Scenario: A document linked to a file outside the repository
- **WHEN** a repository's `SECURITY.md` is a symbolic link to a file outside the repository
- **THEN** a step MUST NOT read that file, and its content MUST NOT appear in any result, evidence, consultation, or model request
- **AND** a `file_exists` step for `SECURITY.md` MUST NOT count it as found
- **AND** a step that would have read it MUST record `SECURITY.md` in `skipped_outside_repository`

#### Scenario: A directory linked outside the repository
- **WHEN** `docs` is a symbolic link to a directory outside the repository and a step's glob is `docs/*.md`
- **THEN** a file under it MUST NOT be read, and the step MUST record `docs`, not the names of the files it leads to

#### Scenario: A link that stays inside the repository
- **WHEN** `README.md` is a symbolic link to `docs/README.md` in the same repository
- **THEN** it MUST be read and counted as present like any other file

### 3.1 Pass Execution Order

```
Passes execute in TOML declaration order. Typical ordering:
  file_exists / exec  →  regex  →  llm_eval  →  manual
          ↓                 ↓          ↓           ↓
    Exact checks       Heuristics   AI eval   Human review
    (high conf)        (med conf)              (fallback)
```

The framework does not enforce a particular phase ordering. Controls MAY declare passes in any order. The convention above reflects decreasing confidence and increasing cost.

#### Scenario: Declaration order respected regardless of handler type
- **WHEN** a control declares passes in non-conventional order (e.g., `manual` before `exec`)
- **THEN** the orchestrator MUST still execute them in declaration order
- **AND** the handler type MUST NOT affect execution order

### 3.2 file_exists Handler

**Purpose**: High-confidence file existence checks with binary outcomes

**TOML Schema**:
```toml
[[controls."EXAMPLE".passes]]
handler = "file_exists"
files = ["SECURITY.md", ".github/SECURITY.md"]
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `handler` | `str` | MUST be `"file_exists"` |
| `files` | `list[str]` | Paths/globs where ANY match passes |
| `max_depth` | `int` | Search subdirectories up to this depth for non-glob entries (default: 0, repository root only) |

**Behavior**:
1. If any file in `files` matches → PASS
2. If no file matches → FAIL

File paths in `files` are resolved case-exactly on every filesystem; candidate paths that do not match the on-disk directory entry case verbatim are not matched.

**Ceiling**: `{fail}`; `{pass, fail}` with `existence = true` (section 3.0.1). A file being present says nothing about its content, so a presence step concludes PASS only for a control whose requirement is literally that the file exists.

#### Scenario: File found
- **WHEN** a `file_exists` handler is invoked
- **AND** at least one path in `files` matches an existing file
- **THEN** the handler MUST return PASS

#### Scenario: No file found
- **WHEN** a `file_exists` handler is invoked
- **AND** no path in `files` matches an existing file
- **THEN** the handler MUST return FAIL

### 3.3 exec Handler

**Purpose**: Execute external commands for verification

**TOML Schema**:
```toml
[[controls."EXAMPLE".passes]]
handler = "exec"
command = ["kusari", "repo", "scan", "$PATH", "HEAD"]
pass_exit_codes = [0]
fail_exit_codes = [1]
output_format = "json"
expr = 'output.json.status == "pass" && size(output.json.issues) == 0'
timeout = 300
env = { "TOOL_VERBOSE" = "true" }
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `handler` | `str` | MUST be `"exec"` |
| `command` | `list[str]` | Command and arguments (supports `$PATH`, `$OWNER`, `$REPO`, `$BRANCH`) |
| `pass_exit_codes` | `list[int]` | Exit codes that indicate PASS (default: `[0]`) |
| `fail_exit_codes` | `list[int]` | Exit codes that indicate FAIL |
| `output_format` | `str` | `text` (default) or `json`; with `json`, stdout is parsed into `output.json` |
| `expr` | `str` | CEL expression over `output` and `project` (section 3.7) |
| `expr_decides` | `bool` | Common step field: on a handler PASS, `expr` alone decides, true PASS and false FAIL (section 3.7) |
| `timeout` | `int` | Timeout in seconds (default: 300) |
| `env` | `dict` | Additional environment variables, applied before the child-environment rule below |
| `cwd` | `str` | Working directory (default: the repository) |
| `effects`, `offline` | | Remediation steps only: preview declarations (section 4.4) |

These are the step type's declared `settings` (section 3.0.3); any other key fails loading.

**Security**:
- Commands are executed as a list (no shell interpolation)
- Variable substitution only replaces whole tokens or substrings safely

**Child environment** (#752): the command receives a copy of the parent environment, then the step's `env` overrides. After those overrides, `GH_TOKEN` and `GITHUB_TOKEN` are omitted when the value is exactly `""`. Any other value is kept. The parent environment is not modified. An exec remediation uses this same handler, including its scratch-copy preview and its apply (section 4.4).

**Broken measurements**: a command whose binary is not installed is ERROR, class `missing_tool`; a timeout is ERROR, class `timeout`. Neither is FAIL. An unusable working directory produces ERROR, class `unavailable`.

**No repository identity** (#334): when the command uses `$OWNER` or `$REPO` and the context has no value for it (no git remote, and none was given), the handler returns ERROR, class `unavailable`, and does not run the command, even when the step declares `fail_exit_codes`. The `mcp` handler does the same for a string argument that uses them, without calling the tool.

**Undeclared exit codes**: an exit code in neither `pass_exit_codes` nor `fail_exit_codes` is not PASS or FAIL. Its class comes from the command's exit code and stderr, first match wins (#562, #752):

| Evidence | Class |
|----------|-------|
| A rate-limit message (`api rate limit exceeded`, `secondary rate limit`, `abuse detection mechanism`) | `rate_limit` |
| An authentication message (`http 401`, `bad credentials`, `requires authentication`, `gh auth login`, `authentication token`, `not logged in`) | `auth` |
| Exit code 127, or stderr says the command was not found | `missing_tool` |
| A connection error: name resolution, connection refused, reset, or timed out, network or host unreachable, a TLS or certificate failure, or git's `unable to access` | `network` |
| A CLI argument rejection: clap's `invalid value '<value>' for '--<flag>'`, or the phrases `unexpected argument`, `unrecognized subcommand`, `a value is required`, or `the following required arguments were not provided` | `usage` |
| Anything else | `unexpected_exit` |

Matching is a case-insensitive substring, except the invalid-value row, which is only that clap shape. A bare `error:`, a bare `invalid`, exit code 2 by itself, and help text do not select `usage`. `error: no inputs collected` and `error: unrecognized input` are about what the tool was given to read, not its arguments, and stay `unexpected_exit`.

Every class in the table except `usage` leaves the step INCONCLUSIVE. `usage` means the check did not run: the step is ERROR. In both cases the message names the command, the exit code, and the start of stderr. Later steps still run; when none of them concludes, a `usage` step makes the control ERROR and `error.cause` is that message (#752).

An exit code listed in `pass_exit_codes` or `fail_exit_codes` stays PASS or FAIL with no `error_class`, including when stderr contains one of the `usage` phrases.

#### Scenario: CEL expression evaluated
- **WHEN** an `exec` step has an `expr` field and the exit code gives PASS or FAIL
- **THEN** the expression MUST be evaluated after the command, and the step result MUST follow the outcome rules of section 3.7
- **AND** an expression that cannot be evaluated, or is not boolean, MUST make the step ERROR, class `evaluation`

#### Scenario: Exit code evaluation
- **WHEN** an `exec` handler runs
- **THEN** the handler MUST evaluate the exit code against `pass_exit_codes` and `fail_exit_codes`
- **AND** an exit code in neither list MUST NOT give PASS or FAIL

#### Scenario: Empty GitHub token is omitted from the child environment
- **WHEN** an `exec` step or an exec remediation runs, including a scratch-copy preview and an apply
- **AND** `GH_TOKEN` or `GITHUB_TOKEN` is exactly `""` after the step's `env` overrides
- **THEN** that name MUST be absent from the child environment
- **AND** a non-empty value MUST be passed through unchanged
- **AND** the parent environment MUST be unchanged

#### Scenario: Undeclared exit code with no identified cause
- **WHEN** an `exec` command exits with a code in neither list and its stderr shows no rate limit, authentication failure, missing command, connection error, or CLI argument rejection (for example `grep` exiting 2 on a missing directory, `git` exiting 2 with `error: No such remote`, or zizmor exiting 3 with `error: no inputs collected`)
- **THEN** the step MUST carry class `unexpected_exit`, not `network` or `usage`
- **AND** its message MUST name the command, the exit code, and an excerpt of stderr
- **AND** the step MUST be INCONCLUSIVE

#### Scenario: Undeclared exit is a CLI argument rejection
- **WHEN** an `exec` command exits with a code in neither list and its stderr matches a `usage` phrase in the table above (for example zizmor exiting 2 with `error: invalid value '' for '--gh-token <GH_TOKEN>'`)
- **THEN** the step MUST be ERROR with class `usage`
- **AND** its message MUST name the command, the exit code, and an excerpt of stderr
- **AND** when no later step concludes, the control MUST be ERROR and `error.cause` MUST be that message

### 3.4 regex Handler

**Purpose**: Regex-based content analysis

**TOML Schema**:
```toml
[[controls."EXAMPLE".passes]]
handler = "regex"
files = ["SECURITY.md", "README.md", "docs/*.md"]
pattern = { patterns = { has_email = '[\w.-]+@[\w.-]+', has_disclosure = '(?i)disclos|report|vulnerabilit' } }
pass_if_any = true
fail_on_miss = false
```

**Fields** (`regex` and its alias `pattern`):

| Field | Type | Description |
|-------|------|-------------|
| `handler` | `str` | `"regex"` or `"pattern"` |
| `files` | `list[str]` | File paths/globs to search |
| `file` | `str` | Legacy single file; `"$FOUND_FILE"` names the file a preceding `file_exists` step found |
| `pattern` | `str` or `{patterns = dict[str, str]}` | One regex, or named regexes (name -> regex) under `patterns` |
| `pass_if_any` | `bool` | PASS if any pattern matches (default: true); false requires every file and pattern to match |
| `min_matches` | `int` | Matches needed per pattern per file (default: 1) |
| `exclude_files` | `list[str]` | Exclude mode: globs whose presence is reported (see below) |
| `max_depth` | `int` | Search subdirectories up to this depth for non-glob entries (default: 0) |
| `fail_on_miss` | `bool` | FAIL instead of INCONCLUSIVE on no match, including when none of the listed `files` exist (default: false). Step field; requires `fail` in the step's effective set. |
| `expr` | `str` | CEL expression over `output` (the handler's evidence) and `project` (section 3.7) |

These are the step type's declared `settings` and common step fields (section 3.0.3); any other key, such as a top-level `patterns`, fails loading.

**Ceiling**: `{fail}`; `{pass, fail}` with `existence = true` (section 3.0.1). A keyword match is evidence that a document mentions something, not that it satisfies the control.

**Behavior** (match mode):
1. Match per `pass_if_any` -> PASS
2. No match -> INCONCLUSIVE, unless `fail_on_miss = true` -> FAIL
3. No files resolved -> INCONCLUSIVE, unless `fail_on_miss = true` and the step lists `files` -> FAIL: none of the files the step looks in exists, which is the strongest miss

File resolution in `files` and `exclude_files` is case-exact across all filesystems, and repeated paths resolving to the same underlying physical file are deduplicated.

Exclude mode (`exclude_files`) is unchanged: no files found -> PASS, files found -> FAIL, usually refined by `expr`.

#### Scenario: Pattern match found
- **WHEN** a `regex` handler is invoked with `pass_if_any = true`
- **AND** at least one pattern matches in any file
- **THEN** the handler MUST return PASS

#### Scenario: No match without fail_on_miss
- **WHEN** a `regex` handler is invoked without `fail_on_miss`
- **AND** no patterns match in any file
- **THEN** the handler MUST return INCONCLUSIVE and evaluation MUST continue

#### Scenario: No match with fail_on_miss
- **WHEN** a `regex` handler is invoked with `fail_on_miss = true`
- **AND** no patterns match in any file
- **THEN** the handler MUST return FAIL

#### Scenario: No listed file exists, with fail_on_miss
- **WHEN** a `regex` handler is invoked with `files` and `fail_on_miss = true`
- **AND** none of the listed files exists
- **THEN** the handler MUST return FAIL

#### Scenario: No listed file exists, without fail_on_miss
- **WHEN** a `regex` handler is invoked with `files` and without `fail_on_miss`
- **AND** none of the listed files exists
- **THEN** the handler MUST return INCONCLUSIVE and evaluation MUST continue

### 3.5 llm_eval Handler

**Purpose**: AI-assisted verification for ambiguous cases

**TOML Schema**:
```toml
[[controls."EXAMPLE".passes]]
handler = "llm_eval"
prompt = """
Evaluate whether the SECURITY.md file adequately explains:
1. How to report vulnerabilities
2. Expected response timeline
3. Disclosure policy
"""
files_to_include = ["SECURITY.md", "README.md"]
analysis_hints = ["Look for contact information", "Check for timeline mentions"]
confidence_threshold = 0.8
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `handler` | `str` | MUST be `"llm_eval"` |
| `prompt` | `str` | Inline prompt template (default / automated generator prompt) |
| `generated_marker` | `str` | Optional marker string; when present in any included file, `prompt` is used instead of `handwritten_prompt` (#651) |
| `handwritten_prompt` | `str` | Optional alternative prompt used when `generated_marker` is not found in included file contents (#651) |
| `files_to_include` | `list[str]` | Files to include in LLM context. Supports `$FOUND_FILE` to reference the file discovered by a preceding `file_exists` handler. |
| `analysis_hints` | `list[str]` | Hints to guide analysis |
| `handwritten_analysis_hints` | `list[str]` | Optional hints paired with `handwritten_prompt` (#651) |
| `confidence_threshold` | `float` | Passed to the model with the consultation. Since feature 041 a judgment's confidence is recorded with it but is never a decision input: a judgment never concludes a control. |

**Prompt variant selection**: When `handwritten_prompt` is defined, the handler selects `prompt` if `generated_marker` is defined and occurs anywhere in an included repository file's full content (scanned separately from the 10KB `file_contents` preview sent to the model, while still reading only files inside the repository); otherwise it selects `handwritten_prompt` (and `handwritten_analysis_hints` if defined). The selected variant is recorded in evidence under `llm_prompt_variant` (`default` or `handwritten`).

**`files_to_include` resolution**: The handler MUST resolve `$FOUND_FILE` entries by looking up `found_file` in `context.gathered_evidence`. Each resolved file path MUST be read (up to 10KB per file, max 5 files) and included as `file_contents` in the `consultation_request`. File paths that are not absolute MUST be resolved relative to `context.local_path`. Files that cannot be read MUST be silently skipped. A file that resolves outside the repository MUST NOT be read and is recorded in the result's `skipped_outside_repository` (section 3.0.4). Files to include are resolved case-exactly on every filesystem, and duplicate paths resolving to the same physical file are deduplicated before reading. Similarly, `llm_extract` resolves candidate files case-exactly on every filesystem and deduplicates physical files before gathering content.

**Ceiling**: `{}`. The handler returns INCONCLUSIVE with a `consultation_request`; with `stop_on_llm` the control becomes `PENDING` with `pending.kind = "llm_judgment"` (section 5.4). A model judgment never concludes PASS. No promotion to conclude PASS exists for a model judgment.

**Judged content and evidence digest.** The content a judgment is checked against is the step's `file_contents` (the files it read, as capped above). The evidence digest is `sha256:` followed by the SHA-256 of a canonical JSON encoding of that content together with the step's rubric (`prompt` and `analysis_hints`), so a confirmation lapses when either the files or the rubric change. Other gathered evidence (earlier steps' outputs, other controls' statuses) is not part of the digest.

**Citations.** A judgment carries `cited_evidence`: verbatim excerpts of the judged content. An excerpt is found when, after collapsing every run of whitespace to one space in both, it occurs in one of the judged files. A positive judgment MUST cite at least one excerpt. Any cited excerpt that is not found makes the judgment invalid, whatever its verdict.

#### Scenario: Positive judgment
- **WHEN** a model judgment says the evidence satisfies the control
- **AND** it cites at least one excerpt and every excerpt it cites appears verbatim (whitespace-normalized) in the content it was given
- **THEN** the control MUST be `PENDING` with `pending.kind = "confirmation"` and a `candidate` block (a PASS candidate)
- **AND** it MUST count as non-compliant until an operator confirms it

#### Scenario: Unverifiable citation
- **WHEN** a judgment cites an excerpt not present in the content it was given, or a positive judgment cites nothing
- **THEN** no PASS candidate MUST be produced, nothing MUST be stored, and the control MUST be WARN, naming the excerpts not found

#### Scenario: Negative judgment
- **WHEN** a model judgment says the evidence does not satisfy the control
- **THEN** the control MUST be FAIL with authority `suggestive` and `concluded_by = "llm_judgment"`

#### Scenario: Inconclusive judgment
- **WHEN** a model judgment says the evidence is insufficient to decide
- **THEN** the control MUST be WARN

#### Scenario: Model service failure
- **WHEN** the model service times out or errors
- **THEN** the control MUST be ERROR with the cause (class `unavailable`, or `evaluation` when the model's answer could not be used), never WARN or FAIL

### 3.6 manual Handler

**Purpose**: Fallback for human verification

**TOML Schema**:
```toml
[[controls."EXAMPLE".passes]]
handler = "manual"
steps = [
    "Review contributor vetting process",
    "Verify maintainer identity verification",
    "Check access control documentation"
]
docs_url = "https://baseline.openssf.org/..."
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `handler` | `str` | MUST be `"manual"` |
| `steps` | `list[str]` | Verification steps for human reviewer |
| `docs_url` | `str` | Link to verification documentation |

**Behavior**: The manual handler always returns INCONCLUSIVE (resulting in WARN status), providing verification steps for human reviewers.

#### Scenario: Manual handler always inconclusive
- **WHEN** a `manual` handler is invoked
- **THEN** it MUST return INCONCLUSIVE
- **AND** the verification steps MUST be included in the result details

### 3.7 CEL Expressions

A step may carry an `expr`: a Common Expression Language condition that must hold for the step's result to stand.

**TOML Schema**:
```toml
[[controls."EXAMPLE".passes]]
handler = "exec"
command = ["kusari", "scan"]
output_format = "json"
expr = 'output.json.status == "pass" && size(output.json.issues) == 0'
```

**Names by step type.** Each step type declares the names its expressions may use (`expression_names`, section 3.0.3). A step type with none does not accept `expr`.

| Step type | Names | Evaluated by |
|-----------|-------|--------------|
| `exec` | `output` (`stdout`, `stderr`, `exit_code`, `json`), `project` | the orchestrator, after the handler |
| `regex`, `pattern` | `output` (the handler's evidence, e.g. `any_match`, `files_found`, `results`), `project` | the orchestrator, after the handler |
| `gh_api` | `response` (`status_code`, `body`) | the handler (section 3.8) |
| `mcp` | `result` (the tool's response) | the handler |

`project` holds the usable project context values the driver resolved (section 7.4): confirmed values, plus values concluded by detection. In an audit, detection runs only for auto-detectable keys with detectors referenced by selected verification steps' `when` clauses. These usable values are keyed by canonical name (for example `project.ci_provider`). It is not the context `when` clauses read: that context also holds this run's detections and the values read from `.project/project.yaml`, which have their own trust rules (section 14) and are not usable values. Reading a key that is not usable, such as an unconfirmed candidate or a raw `.project/project.yaml` value, is an evaluation error, never an absent value that happens to make the expression true. A driver that supplies no usable values binds `project` to an empty mapping.

**Functions**:

| Function | Description |
|----------|-------------|
| `file_exists(path)` | Whether `path`, relative to the audited repository, exists inside it; a path that resolves outside the repository does not exist (section 3.0.4) |
| `json_path(obj, path)` | Value at a JMESPath expression in `obj` |

**Field presence.** Whether a field exists is tested with the CEL `has()` macro, for example `has(output.json.required_pull_request_reviews)`. cel-python has no overload that compares a map to `null`, so an existence check written as `output.json.required_pull_request_reviews != null` raises an evaluation error.

**Outcome rules** for an expression evaluated by the orchestrator. It runs only when the handler returns PASS or FAIL; a WARN, INCONCLUSIVE, or ERROR result is unchanged.

| Expression result | Handler result | Step result |
|-------------------|----------------|-------------|
| true | PASS | PASS |
| false | PASS | INCONCLUSIVE |
| false | FAIL | FAIL |
| true | FAIL | INCONCLUSIVE |
| does not compile, cannot be evaluated, or is not boolean | PASS or FAIL | ERROR, class `evaluation` |

**An expression that decides.** A step may set `expr_decides = true` when its handler's own PASS means only that the measurement ran, and the expression reads the verdict from its output. A scanner that exits with an accepted code whether or not it found anything is the usual case. When the handler returns PASS, the expression alone decides:

| Expression result | Handler result | Step result |
|-------------------|----------------|-------------|
| true | PASS | PASS |
| false | PASS | FAIL |
| does not compile, cannot be evaluated, or is not boolean | PASS | ERROR, class `evaluation` |
| (not evaluated) | FAIL, WARN, INCONCLUSIVE, or ERROR | unchanged |

The step's effective set (section 3.0.1) still applies: a PASS or FAIL concludes only when the step may conclude it. `expr_decides` requires `expr`, and is accepted only on step types whose expression the orchestrator evaluates (`exec`, `regex`, `pattern`); `gh_api` and `mcp` evaluate their own expression, which already decides. OSPS-BR-01.01 and OSPS-AC-04.02 set it on their zizmor steps, so a matching finding is FAIL (feature 044, FR-015).

On ERROR the step's evidence keeps the handler's evidence and adds `expr` and `expr_error`. A broken expression is a broken measurement: it is neither PASS nor FAIL (section 3.0), whatever the handler returned.

**Load-time check.** When controls load, each `expr` is compiled and its free names are collected (names bound by the comprehension macros `exists`, `all`, `exists_one`, `map`, and `filter`, and function names, are not free). Loading fails, naming the control, the step, and the name, when the expression does not compile, when it uses a name its step type does not provide (for example `response` on an `exec` step, or a misspelled `ouput`), or when the step type accepts no `expr` (section 3.0.3).

**Limits**: evaluation is sandboxed with a 1 second timeout; CEL is not Turing complete.

#### Scenario: An expression cannot be evaluated
- **WHEN** a step's handler returns PASS and its expression cannot be evaluated (for example `output.json` is missing because the command printed no JSON)
- **THEN** the step result MUST be ERROR, class `evaluation`, and it MUST NOT conclude the control

#### Scenario: A non-boolean expression
- **WHEN** a step's expression evaluates to a value that is not `true` or `false`
- **THEN** the step result MUST be ERROR, class `evaluation`

#### Scenario: An expression reads an unconfirmed project value
- **WHEN** an expression reads `project.<key>` and the key holds only a candidate
- **THEN** the step result MUST be ERROR, class `evaluation`

#### Scenario: An expression that decides finds a failure
- **WHEN** a step with `expr_decides = true` has a handler PASS and its expression evaluates false
- **THEN** the step result MUST be FAIL

#### Scenario: expr_decides on a step type without expressions
- **WHEN** a `file_exists` step sets `expr_decides = true`
- **THEN** loading MUST fail naming the control and the step

#### Scenario: An expression names data its step type does not provide
- **WHEN** an `exec` step declares `expr = 'response.body.x'`
- **THEN** loading MUST fail naming the control, the step, and `response`

### 3.8 gh_api Handler

**Purpose**: Status-aware platform API checks. `gh api` exits 1 for 401, 403, 404, and 429 alike, so an `exec` step cannot tell "does not exist" from "not permitted to see". `gh_api` sees the HTTP status and only statuses the step declares in `fail_on_status` may prove failure.

**TOML Schema**:
```toml
[[controls."EXAMPLE".passes]]
handler = "gh_api"
endpoint = "/repos/$OWNER/$REPO/branches/$BRANCH/protection"
fail_on_status = [404]
expr = 'has(response.body.required_pull_request_reviews)'
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `handler` | `str` | MUST be `"gh_api"` |
| `endpoint` | `str` | API path (supports `$OWNER`, `$REPO`, `$BRANCH`) |
| `fail_on_status` | `list[int]` | HTTP statuses that prove failure (step field) |
| `expr` | `str` | CEL over `response.status_code` and `response.body` (the parsed JSON body); `true` -> PASS, `false` -> FAIL. Evaluated by the handler, not by the post-step of section 3.7, so `output.*` and `project.*` are not bound. Response headers are not available (`gh api` does not expose them). |
| `evidence_fields` | `list[str]` | Top-level `response.body` keys kept in the stored evidence. When set, every other body key is dropped from evidence, and so from reports and attestations; `expr` still evaluates against the full response. |
| `auth_fields` | `dict[str, str]` | Response body keys visible only with specific permissions (e.g. organization owners), mapped to reasons. When a 2xx response omits any of these keys, the handler returns ERROR, class `auth`, naming the field and permission needed. |

**Ceiling**: `{pass, fail}`.

**Behavior**:
1. 2xx: if an `auth_fields` key is absent from the response body -> ERROR, class `auth`; otherwise `expr` decides (no `expr`: PASS); an `expr` that cannot be evaluated over the response -> ERROR, class `evaluation`
2. 429, or a 403 whose message is a rate limit -> ERROR, class `rate_limit`, even when the status is in `fail_on_status` (a rate limit never proves failure)
3. A status in `fail_on_status` -> FAIL
4. 401 / 403 -> ERROR, class `auth`
5. 5xx, transport failure, or any other status not declared -> ERROR, class `unavailable`
6. `gh` not installed -> ERROR, class `missing_tool`

A response that is ambiguous between "not found" and "not permitted to see" is ERROR unless the step declares otherwise.

**Evidence**: `endpoint` (after substitution), `response` (`status_code`, `body`, limited to `evidence_fields` when declared), and on a non-2xx answer the `gh` error text.

**Personal records**: an endpoint that returns people's account records is a personal record. These are the endpoints (and every path under them; the query string is ignored), where `*` is any one path segment, a literal or a variable such as `$OWNER` or `{org}`:

| Endpoint | Returns |
|----------|---------|
| `/user` | the auditor's own account (and, under it, for example `/user/emails`) |
| `/users/*` | a named person's account |
| `/orgs/*/members` | an organization's members |
| `/orgs/*/outside_collaborators` | an organization's outside collaborators |
| `/orgs/*/teams/*/members` | a team's members |
| `/repos/*/*/collaborators` | a repository's collaborators (and, under it, a collaborator's permission record) |

A `gh_api` step reading a personal record MUST declare `evidence_fields`, listing only the fields its check needs; loading fails otherwise (section 3.0.3). An `exec` step whose command runs `gh api` against a personal record fails loading: its output would carry the whole record, so the check belongs in a `gh_api` step with `evidence_fields`. OSPS-AC-01.01 reads `/user` with `evidence_fields = ["login", "two_factor_authentication"]`, so the auditor's email, location, company, and biography never reach evidence, JSON output, or attestations (feature 044).

**Recorded responses**: the handler calls the platform through `darnit.core.utils.gh_api_with_status`. `set_gh_api_responder(responder)` routes every such call (including the `github_branch_protection` plugin handler's) through a responder instead of `gh`; `RecordedGhApi({path: {status, body, error}})` serves recorded responses keyed by API path, answers an unrecorded path as a transport failure (status 0), and with `gh_missing = True` answers as if `gh` were not installed. Tests and the adversarial corpus (section 5.5) use it to run platform checks offline and deterministically. Platform writes (`gh_api_write`, section 4.5) go through the same seam: the responder is called with `(method, endpoint, body)` and returns `(body, status, error)`; GET-only responders keep working, and `RecordedGhApi` also serves keys of the form `"PUT /repos/o/r/branches/main/protection"` and records each request body in `.calls`.

#### Scenario: Declared status proves failure
- **WHEN** a `gh_api` step with `fail_on_status = [404]` receives 404
- **THEN** the handler MUST return FAIL

#### Scenario: Undeclared status is a broken measurement
- **WHEN** a `gh_api` step receives 404 without declaring it, or receives 401, 403, 429, or 5xx
- **THEN** the handler MUST return ERROR with the cause

#### Scenario: No repository identity
- **WHEN** a `gh_api` step's endpoint uses `$OWNER` or `$REPO` and the context has no value for it (no git remote, and none was given)
- **THEN** the handler MUST return ERROR, class `unavailable`, without calling the platform, even when the step declares `fail_on_status`
- **AND** the `github_branch_protection` handler MUST do the same for a missing owner or repo

#### Scenario: A rate limit never proves failure
- **WHEN** a `gh_api` step declares `fail_on_status = [403]` and receives a rate-limit 403
- **THEN** the handler MUST return ERROR, class `rate_limit`

#### Scenario: Personal record without evidence_fields
- **WHEN** a `gh_api` step reads `/user`, `/user/emails`, `/users/someone`, `/orgs/$OWNER/members`, or `/repos/$OWNER/$REPO/collaborators` and declares no `evidence_fields`
- **THEN** loading MUST fail naming the control and the step

#### Scenario: exec reading a personal record
- **WHEN** an `exec` step's command is `["gh", "api", "/orgs/$OWNER/members"]`
- **THEN** loading MUST fail naming the control and the step, and directing the author to `gh_api` with `evidence_fields`

#### Scenario: Evidence limited to declared fields
- **WHEN** a `gh_api` step with `evidence_fields = ["login", "two_factor_authentication"]` receives a body that also has `email` and `bio`
- **THEN** the stored evidence MUST contain only `login` and `two_factor_authentication` in `response.body`

#### Scenario: Permission-gated response field omitted
- **WHEN** a `gh_api` step with `auth_fields` receives 200 but the response omits a declared key
- **THEN** the handler MUST return ERROR, class `auth`, naming the field

---

## 4. Built-in Remediation Actions

### 4.1 Overview

Remediations can be:
1. **Declarative** - Defined entirely in TOML using built-in actions
2. **Hybrid** - TOML config with Python handler reference
3. **Custom** - Full Python implementation via plugin

A control's remediation is an ordered list of handler invocations under `[controls."ID".remediation]`. The built-in remediation handlers are `file_create` (4.3), `exec` (4.4), `platform_setting` (4.5), `project_update` and `yaml_inject` (4.6), and `manual` (4.7).

```toml
[controls."OSPS-VM-02.01".remediation]
safe = true

[[controls."OSPS-VM-02.01".remediation.handlers]]
handler = "file_create"
path = "SECURITY.md"
template = "security_policy_standard"
project_reference = "security.policy"
```

**Remediation fields** (on `[controls."ID".remediation]`):

| Field | Type | Description |
|-------|------|-------------|
| `handlers` | array of tables | Ordered handler invocations. Each has `handler`, the handler's declared settings (section 3.0.3; any other key fails loading), and an optional `when` |
| `strategy` | `"all"` \| `"first_match"` | `all` (default) runs every handler whose `when` matches; `first_match` stops after the first |
| `requires_context` | list | Context requirements (section 7.3) |
| `safe` | `bool` | Default `true`. `false` means every step of this remediation requires individual approval in a batch apply, under every remediation policy (section 15.3) |
| `requires_api` | `bool` | Descriptive metadata: the remediation needs platform API access. It changes no behavior |

**Removed** (feature 043): the `api_call` handler (replaced by `platform_setting`), `requires_confirmation` (replaced by `safe = false`), `dry_run_supported` and `dry_run_command` (replaced by plan mode, 4.2, and the exec `effects`/`offline` fields, 4.4). Every remediation property that concerns safety, confirmation, or preview is enforced; a property that would not be enforced is not part of the schema.

#### Scenario: Removed remediation property
- **WHEN** a framework TOML declares a remediation handler `api_call`, or `requires_confirmation`, `dry_run_supported`, or `dry_run_command` on a remediation
- **THEN** loading the framework configuration MUST fail with an error naming the control and the replacement (`platform_setting`, `safe = false`, or plan mode with exec `effects`/`offline`)
- **AND** `validate_sync` MUST reject the property in shipped framework TOML

### 4.2 Plan/Apply Protocol

Every remediation runs in one of two modes. The executor passes the mode to each handler as `HandlerContext.mode` (`Literal["plan", "apply"]`, default `"apply"`).

| Mode | Purpose | Writes |
|------|---------|--------|
| `plan` | Preview: compute, against the current state, exactly what an apply would change | Nothing: no repository file, no platform setting, no run manifest |
| `apply` | Carry out the plan | Only the planned changes: files by the executor, platform settings by the platform engine (4.5) |

**Handler outputs.** In both modes a remediation handler returns its planned changes in its result evidence and does not write them itself:

- `evidence["file_changes"]`: a list of `FileChange`;
- `evidence["change_sets"]`: a list of `ChangeSet` (`platform_setting` only, 4.5).

`FileChange` (models in `specs/043-remediation-safety/data-model.md`):

| Field | Type | Description |
|-------|------|-------------|
| `path` | `str` | Repository-relative path |
| `action` | `"create"` \| `"modify"` \| `"none"` | `none` carries a `reason`: `already_exists`, `user_changes_present`, `when_not_met`, or `created_by_other_control` (with `created_by`, the control that creates the path in this run; 15.2) |
| `ignored` | `bool` | The path matches the repository's ignore rules: it is written but never staged or committed (15.7) |
| `content` | `str \| None` | Resulting content for `create` and `modify` |
| `before_digest`, `after_digest` | `str \| None` | Content digests before and after |
| `project_reference` | `str \| None` | Project field to record after a successful create (4.3) |

**Single writer.** The remediation executor (`RemediationExecutor`) is the only component that writes repository files for a declarative remediation. In apply mode it computes the plan against the current state, then writes each `FileChange` whose action is `create` or `modify`, atomically, and records it in the run manifest (15.6). Before writing a path it checks:

- a path with uncommitted user changes is not written; its `FileChange` becomes `action = "none"`, `reason = "user_changes_present"`, and the outcome reports the conflict;
- a path matched by the repository's ignore rules is written with `ignored = true` and is never staged.

A preview runs the same two checks, read-only, on every planned `FileChange` of a `file_create`, `yaml_inject`, or `project_update` step, of a declared `project_reference`, and of the remediation's `project_update`, so it reports these paths exactly as the apply will. Outside a git work tree neither check applies. A file written earlier in the same apply is not a user change.

Platform settings are written only by the platform engine (4.5). An `exec` step writes through its command in apply mode (4.4); the executor records what it changed when the step succeeded cleanly.

**Plan support.** Handler registration takes a flag `supports_plan` (default `False`): `registry.register(..., supports_plan=True)`. The built-in `file_create`, `project_update`, `yaml_inject`, `manual`, and `platform_setting` handlers register with `supports_plan=True`; `exec` is previewable only as section 4.4 describes. A step whose handler did not register `supports_plan=True` is not run in plan mode; it is reported as "cannot be previewed exactly" (`previewable = False`) and requires individual approval (15.3). A plugin handler without plan support that writes files itself is outside the run manifest, so the git tools never commit those files (15.7).

The Baseline's `generate_threat_model` returns every file it would create or change (the threat model files, and the stale flags of `.project/threatmodel/mitigations.yaml`) as `FileChange`s and never writes. A target that resolves outside the repository makes the step an error with no changes. An existing file is left alone (`none`, `already_exists`) unless `overwrite` is set, and with `overwrite` it is planned as `modify` only when git tracks it; an existing file git does not track (including an ignored file), or any existing file outside a git work tree, stays `none`. It registers plan support: its files record only the UTC date of the scan, never a time of day, so its preview equals its apply and it is approved like any other previewable step (15.3).

**Preview contents.** A preview is a list of `PlanItem`s, one per remediation step:

| Field | Type | Description |
|-------|------|-------------|
| `control_id` | `str` | |
| `step` | `str` | Handler name and index |
| `file_changes` | `list[FileChange]` | Every file to be created or changed, with its resulting content |
| `change_sets` | `list[ChangeSet]` | Every platform field to be changed, with before and after (4.5) |
| `commands` | `list[list[str]]` | Every command that will run |
| `previewable` | `bool` | `False`: "cannot be previewed exactly" |
| `requires_individual_approval` | `bool` | `safe = false`, not previewable, or a high-impact change set under `prompt` (15.3) |
| `digest` | `str` | Digest of the item, used to approve it individually (15.2) |

Templates and `when` clauses are evaluated in plan mode exactly as in apply mode (section 7.11), so a `confirmation required: <key>` stop appears in the preview.

**Preview equals apply.** A preview is computed by the same handler logic as the apply. With no intervening change, the changes an apply makes equal the changes the immediately preceding preview listed. A contract test runs every remediation in every shipped framework TOML in plan mode against a fixture repository with a filesystem snapshot and a recording platform responder, asserts zero writes, then applies and asserts that the applied changes equal the planned ones.

#### Scenario: A preview writes nothing
- **WHEN** a remediation runs with `HandlerContext.mode = "plan"`
- **THEN** no file in the repository, no platform setting, and no run manifest MUST change
- **AND** every handler that registered `supports_plan=True`, including `yaml_inject`, MUST return its planned changes without writing

#### Scenario: Target file already present
- **WHEN** a `file_create` step targets a file that exists and `overwrite` is false
- **THEN** its `FileChange` MUST have `action = "none"` and `reason = "already_exists"`
- **AND** the step MUST NOT count as a change

#### Scenario: Handler without plan support
- **WHEN** a remediation step's handler did not register `supports_plan=True`
- **THEN** the step MUST NOT run in plan mode
- **AND** its `PlanItem` MUST have `previewable = False` and `requires_individual_approval = True`
- **AND** it MUST NOT run in a batch apply unless its `PlanItem.digest` was approved

#### Scenario: Threat model preview equals its apply
- **WHEN** the `generate_threat_model` remediation is previewed and then applied on the same UTC date with no intervening change
- **THEN** its `PlanItem` MUST have `previewable = True`
- **AND** the files the apply writes MUST equal the files the preview listed

#### Scenario: Target file has uncommitted user changes
- **WHEN** a planned `FileChange` targets a path with uncommitted user changes
- **THEN** the executor MUST NOT write the path
- **AND** the `FileChange` MUST be reported with `action = "none"` and `reason = "user_changes_present"`, in the preview and in the apply

### 4.3 file_create

**Purpose**: Create files from templates

```toml
[[controls."OSPS-VM-02.01".remediation.handlers]]
handler = "file_create"
path = "SECURITY.md"
template = "security_policy_standard"  # References [templates.security_policy_standard]
overwrite = false
project_reference = "security.policy"
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `path` | `str` | Target file path (relative to repo root) |
| `template` | `str` | Template name from `[templates]` section |
| `content` | `str` | Inline content (alternative to template) |
| `overwrite` | `bool` | Overwrite existing files (default: false) |
| `llm_enhance` | `str` | Optional prompt for AI-assisted customization of the created file |
| `project_reference` | `str` | Optional dotted project field (`<section.field>`) that describes the created file, recorded after the file is created |

Parent directories of `path` are always created; there is no setting for it (the former `create_dirs` fails loading, section 3.0.3).

**Plan output**: one `FileChange`: `create` (or `modify` with `overwrite = true`) with the rendered content, or `none` with `already_exists`.

**Project references.** A reference to a created file is recorded in project data only from a `project_reference` declared on the step that creates it: a `file_create` step, or a plugin handler that accepts the setting, such as the Baseline's `generate_threat_model`, which records only the file at the step's `path` and not its companion files; no control-to-field table exists outside the framework TOML. After apply, the executor records the reference only if the file was created in this run (it is in the run manifest) and the field is empty or already holds the same path, through the round-trip writer (section 7.9). Otherwise the field is unchanged and the outcome says why. A remediation that creates no file records no reference. An implementation validates each declared `project_reference` against the field's known file locations, so a reference field always describes the kind of file created (a bug report template is never recorded as the security policy).

#### Scenario: file_create with llm_enhance
- **WHEN** a `file_create` handler succeeds
- **AND** the handler config includes an `llm_enhance` field
- **THEN** the remediation result MUST include the enhancement prompt and file path in the result details
- **AND** the MCP layer MAY use this prompt to offer AI-assisted customization of the generated file

An implementation that customizes a created file itself (for example `remediate_audit_findings(enhance_with_llm=True)`) changes only a file whose `FileChange` in this apply has `action = "create"`, writes the new content through the executor's single writer with the same user-changes check (section 4.2), and records the new content's digest in the run manifest, so the file stays committable. A file that existed before the run is never changed. A model's output cannot be computed in advance (FR-023), so each such customization is its own `PlanItem`: `step = "llm_enhance[<path>] of <after_digest of the planned create>"`, `previewable = False`, `requires_individual_approval = True`, listed in the preview as "cannot be previewed exactly". Its digest covers the path and the content the file is created with. At apply, the file is customized only when that item's digest is approved (or a terminal item approver says yes); the approval is recorded with the run's approvals. Otherwise the model is not called, the file keeps the content it was created with (recorded and committable), and the control's outcome names the item as needing individual approval.

#### Scenario: Customization not approved
- **WHEN** AI-assisted customization is requested for a created file and the apply does not carry the digest of its `llm_enhance` plan item
- **THEN** the model MUST NOT be called and the file MUST keep the content it was created with, recorded in the run manifest
- **AND** the outcome MUST name the `llm_enhance` item as needing individual approval

#### Scenario: Customizing a file that already existed
- **WHEN** a `file_create` step's target already existed (`action = "none"`, `already_exists`) and AI-assisted customization is requested
- **THEN** the file MUST NOT be changed

#### Scenario: Existing reference is kept
- **WHEN** `file_create` creates a file whose `project_reference` field already holds a different reference
- **THEN** the field MUST be unchanged
- **AND** the outcome MUST say that the new file was not recorded and why

#### Scenario: Skipped file records nothing
- **WHEN** a `file_create` step's `FileChange` has `action = "none"`
- **THEN** no project reference MUST be recorded for it

### 4.4 exec (remediation)

**Purpose**: Run a local tool that fixes files in the working tree

```toml
[[controls."OSPS-BR-01.01".remediation.handlers]]
handler = "exec"
command = ["zizmor", "--fix=all", "--offline", "$PATH"]
pass_exit_codes = [0, 11, 12, 13, 14]
timeout = 60
effects = "working_tree"
offline = true
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `command` | `list[str]` | Command and arguments (variables as in section 3.3) |
| `pass_exit_codes` | `list[int]` | Exit codes that indicate success (default: `[0]`) |
| `timeout` | `int` | Timeout in seconds |
| `env` | `dict` | Additional environment variables. The child environment is the one in section 3.3, for both the scratch-copy preview and the apply |
| `effects` | `"working_tree"` | Declares that the command changes only files in the working tree. Required for the step to be previewable |
| `offline` | `bool` | Declares that the command needs no network. `true` is required for a scratch-copy preview |

**An exec remediation never changes platform state.** It may change only files in the working tree. Platform settings change only through `platform_setting` (4.5), which reads first, never weakens, and requires approval under the remediation policy. A shipped exec remediation whose command is `gh`, `curl`, `wget`, or `git push` fails `validate_sync`.

**Preview.** A step that declares both `effects = "working_tree"` and `offline = true` is previewable: in plan mode the executor copies the tracked files and the untracked files that are not ignored into a scratch directory, runs the command there, and records the difference as `FileChange`s; the checkout is not touched. A step without both declarations is "cannot be previewed exactly": it is not run in plan mode, its `PlanItem` lists the command with `previewable = False`, and it requires individual approval (15.3).

A step is not run in a scratch copy when any file it would see is a symbolic link whose target is absolute, or is or passes through a symbolic link and resolves outside the repository. Each path is resolved as the operating system resolves it (`realpath`), so a chain of links is followed (for example `sub/inner/d -> ../..` and `a -> sub/inner/d/../x`, which reads as inside the repository but is not): a command writing through such a link would change files outside the scratch copy. Because a relative link can resolve inside the checkout yet outside the copy (for example `../<checkout folder>/SECURITY.md` when the copy is made beside the checkout), the same check is repeated on the scratch copy after copying and before the command runs. The preview is then an error, the step is `previewable = False`, and it requires individual approval (15.3). A relative link that stays inside the repository is copied as a link.

A file the command creates that the checkout's ignore rules exclude is not part of the preview (and is not recorded at apply). A preview whose run does not succeed (an exit code outside `pass_exit_codes`, a missing binary, a timeout), or whose difference a `FileChange` cannot express (a deleted file, a non-text file), is an error, and the step is `previewable = False`. If a file the command would change has uncommitted user changes in the checkout, the preview marks the conflict with `action = "none"` and `reason = "user_changes_present"`, reports that the command will not run, and omits files the command will not touch, matching what the apply does (FR-021).

**Apply.** The command runs in the checkout. The executor compares what the command created or modified with the preview, and records those files in the run manifest only when the step succeeded cleanly: the exit code is in `pass_exit_codes`, the result equals the preview (for a previewable step), no changed file had uncommitted user changes, and the command deleted no file and wrote no non-text file. Otherwise the step is an error, nothing it changed is recorded (so the git tools never commit it), the files stay in the working tree as the command left them, and the outcome (`error`) lists every file the step changed, as written but not recorded, for a person to review by hand; the audit cache is invalidated as for any write. A file the step changed that an earlier step of the same run recorded no longer holds what remediation wrote: it is removed from the run manifest and the outcome says so, so the commit tool commits the run's other files and leaves that one in the working tree. A previewed path that has uncommitted user changes is a conflict: the command is not run and the outcome names the path. A file the command changed that had uncommitted user changes before the step is reported as a conflict. An exit code outside `pass_exit_codes` is an error; a missing binary is ERROR, class `missing_tool`; a timeout is ERROR, class `timeout`.

#### Scenario: Exec apply that differs from its preview
- **WHEN** an applied exec step's changes differ from its preview, or its command exits outside `pass_exit_codes` after writing files
- **THEN** the step MUST be an error and none of the files it changed MUST be recorded in the run manifest
- **AND** the outcome MUST list those files as written but not recorded, and `commit_remediation_changes` MUST NOT commit them

#### Scenario: Failed exec step over a file recorded earlier in the run
- **WHEN** an exec step changes a file an earlier step of the same run wrote and recorded, and then fails
- **THEN** that file MUST be removed from the run manifest and the outcome MUST name it
- **AND** `commit_remediation_changes` MUST commit the run's other recorded files and not that one

#### Scenario: Exec remediation calling a platform command
- **WHEN** a shipped framework TOML declares an exec remediation whose command is `gh`, `curl`, `wget`, or `git push`
- **THEN** `validate_sync` MUST fail, naming the control

#### Scenario: Symbolic link leaving the repository
- **WHEN** a previewable exec step's visible files include a symbolic link whose target is absolute or resolves outside the repository or outside the scratch copy, directly or through a chain of links
- **THEN** the step MUST NOT run in the scratch copy, and the link's target MUST NOT change during the preview
- **AND** its `PlanItem` MUST have `previewable = False` and `requires_individual_approval = True`

#### Scenario: Exec step without preview declarations
- **WHEN** an exec remediation step lacks `effects = "working_tree"` or `offline = true`
- **THEN** the preview MUST label it "cannot be previewed exactly", with its command
- **AND** a batch apply MUST NOT run it unless its `PlanItem.digest` was approved

### 4.5 platform_setting

**Purpose**: Change a hosting-platform setting by the smallest change that satisfies a requirement, never weakening anything already configured

A `platform_setting` step declares a **requirement** on a named **target**, not a payload. One core platform engine (`darnit.remediation.platform`) serves every platform write: it reads the target's current state, decides whether the requirement already holds, plans the minimal operations, applies them under the remediation policy (section 15.1), and reads the result back.

```toml
[[controls."OSPS-QA-07.01".remediation.handlers]]
handler = "platform_setting"
target = "branch_protection"          # branch_protection | repository | vulnerability_reporting
require = { require_approvals = 1 }
branch = "release"                    # optional; default = the repository's default branch
```

**Fields**:

| Field | Type | Description |
|-------|------|-------------|
| `handler` | `str` | MUST be `"platform_setting"` |
| `target` | `str` | `branch_protection`, `repository`, or `vulnerability_reporting` |
| `require` | `dict` | Requirement keys for the target (table below). Unknown keys are rejected when the framework configuration loads |
| `branch` | `str` | `branch_protection` only. Default: the repository's default branch as reported by the platform |

**Targets and requirement keys**:

| Target | Impact | Requirement keys | Stricter direction |
|--------|--------|------------------|--------------------|
| `branch_protection` | `platform` | `require_pull_request = true`, `require_approvals = N` (N >= 1), `prevent_deletion = true`, `prevent_force_push = true`, `enforce_admins = true`, `require_status_checks = [contexts]` | Booleans toward the required value; `require_approvals` is a minimum; status-check contexts must be a superset of the current set (existing ones are kept) |
| `repository` | `high_impact` | `visibility = "public"` | Toward the required value |
| `vulnerability_reporting` | `platform` | `enabled = true` | Toward the required value |

The impact class is fixed by the target kind: repository visibility and any organization-scoped target are `high_impact`; the others are `platform`. Requirement names match the `github_branch_protection` check handler's, so a control's check and its fix use the same vocabulary.

A `platform_setting` `require` value can be `${context.<key>}`. It resolves to the key's usable value (section 7.4), and a list value expands into the list. A key with no usable value defers the requirement, reporting that confirmation is required. A value that resolves empty drops the requirement without planning operations. (Section 11.3 covers `${context.<key>}` in templates only.)

**`ChangeSet`** (one per target in a run; models in `specs/043-remediation-safety/data-model.md`):

| Field | Type | Description |
|-------|------|-------------|
| `target` | `PlatformTarget` | `kind`, `impact`, `owner`, `repo`, `branch` |
| `requirements` | `list[Requirement]` | Every requirement on this target in the run, merged |
| `observed_digest` | `str` | Digest of the `ObservedState` (`fields`, `rules`, `exists`) the plan was computed from |
| `operations` | `list[ChangeOperation]` | `method` (`PUT`, `PATCH`, `POST`), fully substituted `endpoint`, the exact JSON `body`, and `changes`: `{field, before, after}` for every field the operation changes. Empty when already satisfied |
| `satisfied_by` | `"already"` \| `"ruleset"` \| `None` | Why no operation is needed |
| `impact_notes` | `list[str]` | High-impact consequences shown in the preview |
| `digest` | `str` | Digest of `{target, observed_digest, operations}` (section 15.2) |

**Rules** (every remediation policy):

1. **Read first.** The engine reads the target's current state before planning. If any read fails (missing permission, not found, rate limit, network), it plans nothing, writes nothing, and the step is ERROR with the feature 041 `error.class` and `cause`.
2. **Never weaken.** Every `FieldChange.after` is equal to or stricter than its `before`. A setting already equal to or stricter than the requirement is left exactly as it is; a setting the requirement does not name is never removed, loosened, or reset.
3. **Already satisfied, no write.** When the current state, or an active repository or organization ruleset, satisfies the requirement, the change set has no operations and `satisfied_by` says why.
4. **One change set per target.** All requirements on one target in a run (for example `require_pull_request`, `prevent_deletion`, and `require_approvals` on the same branch) are planned together into one change set, so no write undoes another.
5. **Default branch.** The branch is the repository's default branch as reported by the platform, unless a branch is named. If it cannot be read, the step is ERROR.
6. **Read back.** After a write the engine reads the target again and derives the result from comparing the read-back with the requirement, never from response text. A partial write reports exactly the fields that changed.
7. **Supported platforms.** Platform remediation exists for GitHub only. For a repository whose canonical identity is on another platform, the outcome is `manual` with the steps, and no platform call is made.

**Branch protection writes**:

1. `GET /repos/{o}/{r}` for the default branch; `GET .../branches/{b}`: a missing branch is ERROR; `protected = false` is the unprotected state; `protected = true` is followed by `GET .../protection`. Active rules come from `GET /repos/{o}/{r}/rules/branches/{b}`.
2. Unprotected: one `PUT .../protection` that sets only the required settings; every other field is sent at its platform default, which equals the current, unprotected state.
3. Protected: review requirements through `PATCH .../required_pull_request_reviews` with only the fields that must tighten (the approval count is raised to the minimum, never lowered), including when reviews are not yet configured on the protected branch (`PATCH .../required_pull_request_reviews` enables review protection without re-sending the whole protection object; fixes #546), unless another requirement already needs a full `PUT`, in which case reviews fold into that `PUT` so only one write is sent; `enforce_admins` through `POST .../enforce_admins` only when it is off; missing status-check contexts through `POST .../required_status_checks/contexts`, keeping existing `contexts` and `checks`, when status checks are already required. The granular status-checks endpoints answer 404 when status checks are not enabled, so a requirement whose `required_status_checks` is absent from the protection GET, and `prevent_deletion` and `prevent_force_push`, which have no granular endpoint, are applied through one full `PUT` built by translating the current protection into the PUT shape with every existing value preserved and only the required settings added or tightened.
4. The translator is total over a known field list. A protection response containing a field it does not know makes the step ERROR, "cannot preserve unknown protection setting <field>", and nothing is planned.

**Platform calls.** Writes go through `darnit.core.utils.gh_api_write(method, endpoint, payload) -> (body, status, error)`, which sends the JSON body with `gh api -X METHOD --input -` and reads the status. It uses the same responder seam as `gh_api_with_status` (section 3.8).

**`enable_branch_protection`** (MCP tool) is a thin wrapper over the engine: its parameters become `branch_protection` requirements, it defaults to `dry_run = True` (preview only) and `branch = None` (the default branch), and it takes `approve` (a change-set digest). `required_approvals`, `require_pull_request`, `enforce_admins`, `require_status_checks`, and `status_checks` only tighten: existing values are never lowered and existing checks are never removed. A fix declared in TOML and the tool for the same setting produce the same change set; there is no second write path.

#### Scenario: Stricter existing protection is preserved
- **WHEN** the default branch already requires two approvals, required status checks, push restrictions, code-owner review, and linear history
- **AND** a run plans `require_pull_request`, `prevent_deletion`, and `require_approvals = 1` for it
- **THEN** the change set MUST change only the fields the requirements tighten (here at most `allow_deletions: true -> false`)
- **AND** any full `PUT` body MUST preserve every other existing value
- **AND** the read-back MUST show every pre-existing setting unchanged

#### Scenario: Status-checks sub-protection not enabled
- **WHEN** the branch is protected but its protection has no `required_status_checks` and a requirement needs it
- **THEN** the change set MUST NOT use `POST .../required_status_checks/contexts` (which answers 404)
- **AND** it MUST add the setting through the translated full `PUT`, which preserves every other existing value

#### Scenario: Review sub-protection not enabled
- **WHEN** the branch is protected but its protection has no `required_pull_request_reviews` and a requirement needs it
- **THEN** the change set MUST use `PATCH .../required_pull_request_reviews` to enable reviews without re-sending the entire protection object (or fold them into a single `PUT` when another requirement sends one)

#### Scenario: Requirement already satisfied
- **WHEN** the current settings, or an active ruleset, satisfy every requirement on the target
- **THEN** the change set MUST have no operations and `satisfied_by` MUST be `already` or `ruleset`
- **AND** nothing MUST be written

#### Scenario: Current settings cannot be read
- **WHEN** any read of the target fails
- **THEN** no change set MUST be planned and nothing MUST be written
- **AND** the step MUST be ERROR with the cause

#### Scenario: Unknown protection field
- **WHEN** the protection response contains a field the translator does not know and the plan needs a full `PUT`
- **THEN** the step MUST be ERROR "cannot preserve unknown protection setting <field>" and nothing MUST be written

#### Scenario: Partial write
- **WHEN** one operation of a change set succeeds and a later one is rejected
- **THEN** the outcome MUST be `error` and MUST list exactly the fields the read-back shows changed
- **AND** the control MUST NOT be reported `fixed`

#### Scenario: Context reference in platform requirement
- **WHEN** a `platform_setting` step's `require` specifies a `${context.<key>}` reference
- **THEN** it MUST resolve to the key's usable value, expanding list values into the list
- **AND** a key with no usable value MUST defer the requirement, reporting that confirmation is required
- **AND** a key whose value resolves empty MUST drop the requirement without planning operations

### 4.6 project_update and yaml_inject

**`project_update`** sets project data fields:

| Field | Type | Description |
|-------|------|-------------|
| `updates` | `dict[str, Any]` | Dotted path -> value pairs |

Its plan output is one `FileChange` per project file it changes, with the resulting content. In apply mode the executor writes it through the round-trip writer, only to the dotted paths it targets (section 7.9).

**`yaml_inject`** adds a top-level key to YAML files that lack it:

| Field | Type | Description |
|-------|------|-------------|
| `files` | `str` | Glob of YAML files (relative to the repository) |
| `key` | `str` | Top-level key to add (for example `permissions`) |
| `value` | `str` | YAML value to add (for example `{}`) |
| `insert_after` | `str` | Insert after this key (default `on`); otherwise after any leading comments |

Its plan output is one `FileChange` (`modify`, with the resulting content) per matched file that lacks the key. It never writes; the executor does, in apply mode.

### 4.7 manual (remediation)

A `manual` remediation step (`steps`, `docs_url`, as in section 3.6) has no side effects. It registers `supports_plan=True`, so it is previewable and batch-eligible. A control whose remediation reaches only manual steps, whose platform change is not available through the platform's API (for example organization two-factor enforcement, which can be set only in the web UI), or whose platform change runs under the `manual` policy, has outcome `manual` with the steps; the steps state the change's impact.

### 4.8 Templates

Templates support variable substitution and can source their content from inline strings or external files:

```toml
# Inline content
[templates.security_policy_standard]
description = "Standard SECURITY.md template"
content = """
# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities to security@$OWNER.github.io
or use GitHub's "Report a vulnerability" feature.

### Response Timeline
- **Initial Response**: Within 48 hours
- **Status Update**: Within 7 days
- **Resolution Target**: Within 90 days
"""

# External file
[templates.contributing_standard]
description = "Standard CONTRIBUTING.md template"
file = "templates/contributing_standard.tmpl"
```

**Template fields**:

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `content` | `str` | One of `content` or `file` | Inline template content |
| `file` | `str` | One of `content` or `file` | Path to external template file, resolved relative to the TOML file's directory |
| `description` | `str` | No | Human-readable description of the template |

A template entry SHALL have exactly one of `content` or `file`. Having both or neither is a validation error.

The `file` path SHALL be resolved relative to the directory containing the framework TOML file. Absolute paths SHALL be used as-is.

**Variables**:

| Variable | Description |
|----------|-------------|
| `$OWNER` | Repository owner |
| `$REPO` | Repository name |
| `$BRANCH` | Default branch |
| `$YEAR` | Current year |
| `$DATE` | Current date (ISO format) |
| `$MAINTAINERS` | Detected maintainers (if available) |

Variable substitution SHALL apply identically to both inline `content` and file-sourced templates.

**Variable Resolution**: `$OWNER`, `$REPO`, and `$BRANCH` MUST be resolved
using `detect_repo_from_git()` from `darnit.core.utils` — the canonical repo
identity detector. This function prefers the `upstream` git remote over
`origin` so that audits on forks evaluate the upstream project. No other
module SHALL implement repo identity detection logic (parsing git remotes,
calling `gh repo view`, etc.).

**Rendering** (#152): templates render with Jinja, `<< >>` for variables and `<% %>` for blocks. A name the template uses that does not exist fails the render: a misspelled top-level variable or namespace. A key of the `scan`, `project`, or `context` namespace that has no value is not an error: it means "not detected" or "not set" and renders as an empty, false value, so `<% if scan.x %>` and `| default(...)` work. A `context` key that needs confirmation still stops the remediation (section 7.11). A rendered file whose path ends in `.yml`, `.yaml`, or `.json` MUST parse as that format. A render that fails either way, or a template syntax error, stops the remediation while planning: the preview reports the template and the reason as an error, never as a remediation that would apply, and an apply writes nothing.

#### Scenario: Template with inline content
- **WHEN** a `[templates.foo]` entry has `content = "# Header\n..."`
- **THEN** the executor SHALL use the inline string as the template body

#### Scenario: Template with external file
- **WHEN** a `[templates.foo]` entry has `file = "templates/foo.tmpl"`
- **THEN** the executor SHALL read the file relative to the TOML directory and use its contents as the template body

#### Scenario: Variable substitution on file-sourced template
- **WHEN** a template loaded from file contains `$OWNER` and `${context.maintainers}`
- **THEN** the executor SHALL substitute variables identically to inline templates

#### Scenario: Misspelled template variable
- **WHEN** a template contains `<< REOP >>`
- **THEN** the remediation SHALL fail naming the template and the undefined name, in the preview and in an apply, and SHALL write nothing

#### Scenario: Nothing detected
- **WHEN** a template contains `<% if scan.test_command %>` and the scanner detected no test command
- **THEN** the condition SHALL be false and the template SHALL render

#### Scenario: Rendered workflow that does not parse
- **WHEN** a `file_create` step's `path` ends in `.yml` and the rendered content is not valid YAML
- **THEN** the remediation SHALL fail and SHALL write nothing

---

## 5. Sieve Orchestrator

### 5.1 Execution Model

The orchestrator dispatches handler invocations sequentially, stopping at the first result the step may conclude:

```python
for invocation in control.metadata["handler_invocations"]:
    handler = registry.get(invocation.handler)
    result = handler(invocation.config, context)
    allowed = effective_set(handler, invocation)   # section 3.0.1

    if result.outcome == ERROR:
        first_error = first_error or (result.error_class, result.message)
        continue                                      # never concludes FAIL
    if result.outcome == PASS and "pass" in allowed:
        return SieveResult(status="PASS", authority="dispositive", concluded_by=invocation.handler)
    if result.outcome in (FAIL, WARN) and "fail" in allowed:
        return SieveResult(status=result.outcome, authority="dispositive", concluded_by=invocation.handler)
    # anything else is evidence -> continue to next handler
    # (a model step stops here with PENDING only when no error was recorded)

# No step concluded
if first_error:
    return SieveResult(status="ERROR", error={"class": first_error[0] or "evaluation", "cause": first_error[1]})
return SieveResult(status="WARN", authority="suggestive", concluded_by="none")
```

#### Scenario: Handler dispatch replaces pass execution
- **WHEN** the orchestrator evaluates a control
- **THEN** it MUST iterate `metadata["handler_invocations"]` (not a `passes` field on the control object)
- **AND** each invocation MUST be dispatched to its registered handler via the `SieveHandlerRegistry`

#### Scenario: LLM config read from handler invocations
- **WHEN** `verify_with_llm_response` processes a model judgment that leaves the control WARN
- **THEN** it MUST read `verification_steps` from the `manual` handler invocation config
- **AND** it MUST NOT use the judgment's confidence to decide the result (section 3.5)

### 5.1.1 `when` Conditions

A control's `when` decides whether the control applies (false: `N/A`). A step's `when`, on a verification step or a remediation handler (4.1), decides whether that step runs. One function, `darnit.config.when_evaluator.evaluate_when`, evaluates all of them:

- Keys are AND-ed.
- A scalar value must equal the context value. A list value is membership: the context value must be one of the listed values. When the context value is itself a list, a scalar must be in it and every value of a list must be in it.
- A key the context does not hold (absent or null) does not exclude: the control applies and the verification step runs. A remediation handler is the exception: it runs only when every key is present and matches, since acting on an unknown value is the damaging direction; a context key with no usable value stops the control with `confirmation required: <key>` (7.11).
- In an audit, a value read from the audited repository (7.11, audit applicability) excludes a control only when an honored not-applicable claim backs it (14.3), and never excludes a verification step. Each condition is evaluated against the context and against the context with those values replaced by this run's detections (or dropped); the control applies, or the step runs, when either holds.

#### Scenario: List membership runs the control
- **WHEN** a control declares `when = { ci_provider = ["github", "gitlab"] }`
- **AND** the context has `ci_provider = "gitlab"`
- **THEN** the control MUST run its steps and MUST NOT be `N/A`

#### Scenario: A missing key does not skip a verification step
- **WHEN** a verification step declares `when = { has_widgets = true }`
- **AND** the context does not hold `has_widgets`
- **THEN** the step MUST run

#### Scenario: An unconfirmed repository value does not skip a verification step
- **WHEN** a verification step declares `when = { "project.type" = "application" }`
- **AND** the only value for `project.type` is `library`, read from the repository's `.project/project.yaml`
- **THEN** the step MUST run

#### Scenario: A missing key skips a remediation handler
- **WHEN** a remediation handler declares `when = { "scan.app_kusari_inspector" = "true" }`
- **AND** the context does not hold `scan.app_kusari_inspector`
- **THEN** the handler MUST NOT run, and its file is reported `when_not_met`

### 5.2 Result Statuses

| Status | Description | Compliant |
|--------|-------------|-----------|
| `PASS` | Control verified compliant, by a step allowed to conclude PASS or by a confirmed PASS candidate | Yes |
| `N/A` | Not applicable (control `when` false, or an honored not-applicable claim, feature 040) | Excluded |
| `FAIL` | Control verified non-compliant, or a negative model finding | No |
| `WARN` | Needs verification: no step concluded, or a step concluded the evidence is insufficient | No |
| `ERROR` | Broken measurement: platform or API error, missing tool, evaluation error, CLI usage error | No |
| `PENDING` | Awaiting a model judgment (`pending.kind = "llm_judgment"`) or an operator confirmation of a PASS candidate (`pending.kind = "confirmation"`) | No |

`PENDING` replaces the former `PENDING_LLM` status.

Result fields beyond `status`:

| Field | Description |
|-------|-------------|
| `authority` | `dispositive` (a step concluded within its effective set), `suggestive` (no step concluded, or a model finding), `asserted` (a person confirmed it) |
| `concluded_by` | Step handler name, `llm_judgment`, `confirmation`, `inferred_from`, or `none` |
| `error` | `{class, cause}`; present on every ERROR. Classes include `auth`, `rate_limit`, `unavailable`, `missing_tool`, `evaluation`, `usage` (#752), `unexpected_exit` (#562), and the feature 036 classes |
| `pending` | `{kind}`; present on every PENDING |
| `candidate` | Present with `pending.kind = "confirmation"`: `verdict = "pass"`, `reasoning`, `cited_evidence`, `model`, `model_version`, `evidence_digest`, `source` (`harness` or `mcp_agent`) |
| `confirmation` | Present on a PASS from a confirmed candidate: `confirmed_by`, `confirmed_at`, `expires_at` |

**Compliance** is computed in one place (`calculate_compliance`) for every driver, report format, and attestation: a level is compliant only if every applicable control is PASS (N/A excluded per feature 040). FAIL, WARN, ERROR, and PENDING, including a PASS candidate, are non-compliant.

**Reports and attestations** carry these fields and label them for a reader: an ERROR's class and cause as a broken measurement, not a finding about the project; a PENDING result's kind; a PASS candidate as not compliant until confirmed, with its model and number of cited excerpts; a model finding; and a confirmed candidate as asserted, with the confirmer, time, and expiry. A PASS candidate MUST NOT be rendered or attested as PASS: an attestation keeps its status `PENDING` and labels its `candidate` with `confirmed = false` and no verdict. Attestation fields are additive within the current predicate version.

#### Scenario: ERROR is never FAIL
- **WHEN** a step could not measure (API authorization or rate-limit error, missing tool, evaluation error)
- **THEN** the result MUST be ERROR with `error.class` and `error.cause`
- **AND** it MUST NOT be reported as FAIL

#### Scenario: A later step concludes after an ERROR
- **WHEN** a step returns ERROR and a later step concludes within its effective set
- **THEN** the control MUST take the later step's result
- **AND** the ERROR MUST remain in the pass history

#### Scenario: A required MCP server is missing
- **WHEN** an `mcp` step's server is marked required (`optional = false`) and its binary is absent, its handshake fails, or it is unusable
- **THEN** the step MUST return ERROR (class `missing_tool` for an absent binary, `network` otherwise), not FAIL

### 5.3 Evidence Accumulation

Evidence from each pass accumulates and is available to subsequent passes:

```python
context.gathered_evidence["api_check_result"] = {...}
context.gathered_evidence["file_found"] = "/path/to/SECURITY.md"
```

### 5.4 LLM Consultation Protocol

When an LLM pass is reached and `stop_on_llm=True`:

1. Orchestrator returns `PENDING` with `pending.kind = "llm_judgment"` and the consultation request in `evidence.llm_consultation`
2. A judgment arrives from the headless harness's model step or from a coding agent through the `submit_judgment` MCP tool; both paths apply the same rules
3. A positive judgment with verified citations becomes a PASS candidate (`PENDING`, `pending.kind = "confirmation"`), stored operator-side in the feature 040 confirmation store with claim `pass_candidate`; a negative judgment is a suggestive FAIL; an unverifiable citation leaves the control WARN; a model-service failure is ERROR (section 3.5)
4. An operator confirms a candidate through the confirmation flow; later audits report PASS with authority `asserted`, `concluded_by = "confirmation"`, and the confirmer and time, until the evidence digest changes or the confirmation expires

No driver records a verdict for a judgment-requiring control by any other path; the ActionPlan audit step does not accept client-supplied per-control statuses.

**Stored candidates and confirmations.** The confirmation store (`<data root>/trust/confirmations.json`) holds candidates beside confirmations. A candidate is keyed by canonical repository identity, control, claim `pass_candidate`, and evidence digest; it is stored only when the repository identity was named by the operator or CI metadata (never from the checkout's remotes), replaces an earlier candidate for the same repository and control, and removes that control's `pass_candidate` confirmations that no longer apply to its digest. A stored candidate is never a confirmation. When an audit leaves a control `PENDING` (`llm_judgment`), the audit pipeline computes the current evidence digest and applies the store:

| Store holds, for this repository, control, and current digest | Result |
|---|---|
| An unexpired `pass_candidate` confirmation | PASS, authority `asserted`, `concluded_by = "confirmation"`, `confirmation` block (and the `candidate` it confirmed) |
| Only an expired confirmation, or a confirmation for a different digest | `PENDING` (`llm_judgment`): the confirmation lapsed; a new judgment is needed |
| A candidate and no confirmation | `PENDING` (`confirmation`) with the `candidate` block |
| Nothing | `PENDING` (`llm_judgment`) |

**MCP tools.** Every framework server registers, beside `run_next_action` and `submit_action_result`:

```
submit_judgment(
  control_id: str, verdict: "pass" | "fail", reasoning: str,
  cited_evidence: list[str], model: str, model_version: str,
  owner: str, repo: str, host: str = "github.com", local_path: str = "."
) -> {status: "candidate" | "finding" | "rejected" | "error", candidate | finding | rejection | error}
```

It re-runs the audit of `local_path` for that control only to re-gather the control's judged content (the client's copy is never trusted), applies section 3.5, and for a valid positive judgment records the candidate (`source = "mcp_agent"`). A negative judgment returns a suggestive FAIL finding, with the control's current `evidence_digest` so a caller can tell later whether its files changed, and stores nothing; an invalid one returns a rejection naming the excerpts not found and stores nothing. A control that does not reach its model step is rejected.

```
get_judgment_requests(
  owner: str, repo: str, host: str = "github.com", local_path: str = ".",
  control_ids: list[str] | None = None, include_judged: bool = False
) -> {status: "ok", files, requests, remaining, oversized?} | {status: "rejected" | "error", rejection | error}
```

A coding agent obtains what it judges through `get_judgment_requests`, registered beside `submit_judgment` and requiring the same named repository identity. It audits `local_path` the same way and returns one request per control left `PENDING` (`llm_judgment`), optionally limited to `control_ids`: the control's `prompt`, `analysis_hints`, `target_key` when set, `evidence_digest`, and the keys of its files in a shared `files` map. Each `files` entry holds `path`, `digest`, and `content`, where `content` is exactly the content `submit_judgment` checks the control's citations against (including its caps); a file read by several controls appears once, under a distinct key only if its content differs. `gathered_evidence` and the rest of the control's evidence are not returned. A control with a stored candidate for its current digest (`PENDING`, `confirmation`) is left out unless `include_judged` is true, and is listed in `skipped` so the agent does not request it again. Requests are ordered by control id and paged: a page holds whole requests and its serialized result stays under 40,000 bytes (UTF-8), below the size at which a coding agent's client writes a tool result to a file instead of showing it, and `remaining` lists the controls not yet returned, to be passed as `control_ids` on the next call. A single request larger than the page limit is returned alone, with `oversized = true`. The tool records nothing, and `submit_judgment` never trusts its output.

Each `get_judgment_requests` page also carries `procedure`: the ordered steps for judging the page (judge each request from its prompt, hints, and listed files only; call `submit_judgment` once per request with passages copied verbatim; a pass is a PASS candidate and a fail a suggestive finding, never the audit result; fetch the next page with `remaining`). The steps name the repository and checkout the caller passed and hold placeholders for everything else. The procedure text lives in one place in the framework (`darnit.server.procedures`), so a skill or client defers to it instead of restating it.

The compact `summary` output of an audit carries, on each `PENDING` row, `pending.kind` and, for a candidate, `pending.candidate` (its model, reasoning, and number of cited excerpts, never the excerpts), so a client can tell a control awaiting a judgment from one awaiting confirmation without the full evidence.

```
confirm_pass_candidate(
  control_ids: list[str], owner: str, repo: str,
  host: str = "github.com", local_path: str = "."
) -> str
```

An operator confirms candidates through `confirm_pass_candidate`, registered on every framework server beside `submit_judgment` (OpenSSF Baseline also accepts `confirm_project_data(confirm_pass_candidate=[...])`, which runs the same confirmation). It re-gathers the evidence by auditing only the named controls and confirms only a stored candidate whose digest matches the current evidence, recording `confirmed_by`, `confirmed_at`, and `expires_at` (operator policy `confirmation_expiry_days`). An agent calls it only on the operator's explicit instruction.

```
get_pass_candidates(
  owner: str, repo: str, host: str = "github.com", local_path: str = ".",
  control_ids: list[str] | None = None, run_id: str | None = None
) -> {status: "ok", procedure, candidates, ask_user_batch, awaiting_judgment, remaining, note?, oversized?} | {status: "rejected" | "error", rejection | error}
```

An agent obtains what it shows the operator before a confirmation through `get_pass_candidates`, registered beside `confirm_pass_candidate` and requiring the same named repository identity. It audits `local_path` the same way and returns one entry per control left `PENDING` (`confirmation`), optionally limited to `control_ids`, ordered by control id: the control's title and description (from the framework configuration), the judged file paths, and the stored candidate's reasoning, cited passages (verbatim), model, model version, source, and evidence digest. By the store table above, a candidate whose digest no longer matches the current evidence leaves its control `PENDING` (`llm_judgment`), so a stale candidate is never returned; such controls are listed in `awaiting_judgment`, which also holds controls judged `fail` (a finding is not stored). With `run_id`, an entry with a judged file in that run's manifest (15.6) carries `remediation: {run_id, written: true, files, edited_after_write}`, where `files` lists every such judged file as `{path, edited_after_write}`, each comparing the file's current content digest with the manifest's `after_digest`, and the top-level `edited_after_write` is true if any of them is; an unknown run adds a `note` and no `remediation` blocks. `ask_user_batch` holds one question per candidate on the page with the options "Confirm", "Do not confirm", and "Skip for now", no default, and no option that confirms more than one candidate. A page holds at most 4 candidates, the most a client's question tool asks in one call, and stays under 40,000 bytes; a single candidate larger than that is returned alone, with `oversized = true`; `remaining` is as for `get_judgment_requests`. The tool records nothing, and `procedure` (the confirmation procedure, from `darnit.server.procedures`) holds the caller's repository, checkout, and `run_id` and placeholders only, never a candidate value or passage; its call for the next page carries the same `run_id`, so every page marks the documents the run wrote.

A control's judged content (section 3.5) does not depend on any other control, so these subset audits gather exactly what a full audit gathers for that control: operator custom controls and pass overrides are applied first, the level and tag filters next, and then the named controls are selected. A subset audit is never written to the audit cache. The other controls' statuses that a full audit lists in `gathered_evidence` are not part of the judged content or the evidence digest, and a subset audit leaves them out.

**ActionPlan.** For the `audit` step, `submit_action_result` accepts no client payload: the server runs the audit itself and records only the results the engine produced. In-process drivers submit the engine's result object (`run_audit_step`); a plain mapping carrying audit results is rejected with `ResultSchemaMismatch`.

#### Scenario: Stale candidate is not offered
- **WHEN** a control has a stored candidate and its judged file changed after the judgment
- **THEN** `get_pass_candidates` MUST NOT return the candidate
- **AND** the control MUST be listed in `awaiting_judgment`

#### Scenario: Candidate for a document remediation wrote
- **WHEN** `get_pass_candidates` is called with the `run_id` of an apply that wrote the judged file, and the file was edited afterwards
- **THEN** the entry MUST carry `remediation` with `written: true` and `edited_after_write: true`

### 5.5 Adversarial Fixture Corpus

A corpus of small fixture repositories with human-labelled expected outcomes per control (`tests/darnit_baseline/corpus/<fixture>/labels.toml`: `PASS`, `FAIL`, `NOT_PASS`, or `N/A`) measures every step. A corpus run reports, per step and outcome, the correct and incorrect conclusions against the labels, and fails if any step allowed to conclude PASS produces a false PASS, naming the step and fixture. A step not allowed to conclude PASS is eligible for a `promotion` (section 3.0.1) only with zero false PASS results; the promotion's `corpus` field records the corpus version that justified it. Adding a fixture requires only its files and labels.

---

## 6. Plugin Protocol

### 6.1 When to Use Plugins

Plugins are appropriate when:
- Logic cannot be expressed with built-in pass types
- External tool integration requires custom parsing
- Framework-specific semantics need encoding

### 6.2 Entry Point Registration

```toml
# pyproject.toml
[project.entry-points."darnit.implementations"]
openssf-baseline = "darnit_baseline:register"
```

> **For third-party plugin authors**: a step-by-step packaging guide lives at [`docs/packaging-plugins.md`](../packaging-plugins.md), and a minimum-viable copy-paste starter at [`packages/darnit-hello/`](../../packages/darnit-hello/). Both are kept in sync with this spec by CI (`plugin_discovery_smoke` job in `.github/workflows/ci.yml`).

### 6.3 Implementation Protocol

```python
from pathlib import Path

class MyImplementation:
    @property
    def name(self) -> str:
        return "my-framework"

    @property
    def display_name(self) -> str:
        return "My Framework"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def spec_version(self) -> str:
        return "MySpec v1.0"

    def get_framework_config_path(self) -> Path | None:
        # Path to the framework TOML, the source of every control definition
        ...

    def register_handlers(self) -> None:
        # Optional: register custom step types and MCP tool handlers (section 6.4)
        ...
```

`ComplianceImplementation` (`darnit.core.plugin`) is a runtime-checkable protocol with exactly five required members: the properties `name`, `display_name`, `version`, and `spec_version`, and the method `get_framework_config_path()`. Discovery (`darnit.implementations` entry points) accepts an object that has all five and rejects one that lacks any. Extra attributes do not affect discovery, so a plugin that still defines a removed method (Appendix C) is discovered as before; the framework never calls it.

All control definitions MUST originate from the framework TOML and be loaded by the framework's TOML control loader. The protocol has no method that returns or registers controls, SARIF rules, or remediations; the framework reads all three from the TOML. The only supported extension point for custom checking logic is `register_handlers()`, which registers named step types callable from TOML pass definitions.

#### Scenario: Plugin still defines a removed protocol method
- **WHEN** a discovered implementation defines `get_all_controls`, `get_controls_by_level`, `get_rules_catalog`, `get_remediation_registry`, or `register_controls` in addition to the five required members
- **THEN** discovery MUST accept it
- **AND** no audit, listing, or remediation path SHALL call those methods

#### Scenario: Plugin lacks a required member
- **WHEN** an object returned by a `darnit.implementations` entry point has no `get_framework_config_path`
- **THEN** discovery MUST NOT register it as an implementation

#### Scenario: Implementation name differs from its entry point name
- **WHEN** an implementation's `name` is not its `darnit.implementations` entry point name, or a second entry point returns an implementation with a name already discovered
- **THEN** discovery SHALL log a warning naming both, and register the implementation under its `name` as before

#### Scenario: Plugin extends checking with custom handler
- **WHEN** a plugin needs custom checking logic beyond built-in pass types
- **THEN** it SHALL register a named handler via `register_handlers()`
- **AND** the TOML control definition SHALL reference the handler by name in its `passes` configuration

### 6.3.1 No Hardcoded Control IDs in Framework

The `packages/darnit/src/darnit/` source tree SHALL NOT contain hardcoded control definitions registered at module import time. The framework's `sieve/registry.py` module SHALL only provide the `ControlRegistry` class and `register_control()` function — it SHALL NOT call `register_control()` at module scope with hardcoded `ControlSpec` instances.

#### Scenario: Framework registry module is imported
- **WHEN** `darnit.sieve.registry` is imported
- **THEN** zero `register_control()` calls SHALL execute as module-level side effects
- **AND** the global registry SHALL contain zero controls until TOML loading occurs

The global registry is process-wide and keyed by control id, so it holds every control any earlier audit in the process registered. An audit therefore takes its controls from its own framework definition (including controls composed from other frameworks) plus operator custom controls, never from the registry. The registry is used only when no framework definition can be resolved.

#### Scenario: Two frameworks audited in one process (#442)
- **WHEN** a long-lived process (such as the MCP server) audits framework A and then framework B
- **THEN** the audit of B SHALL evaluate exactly the controls it evaluates in a fresh process
- **AND** no control defined only by A SHALL appear in B's results

#### Scenario: Searching framework source for control IDs
- **WHEN** the `packages/darnit/src/darnit/` source tree is searched for patterns like `OSPS-AC-03.01`
- **THEN** no hardcoded OSPS control ID patterns SHALL exist in executable code
- **AND** no `ControlSpec(control_id=...)` constructor calls SHALL exist outside of test files

### 6.4 Handler Registration

`register_handlers()` is the protocol hook through which an implementation registers its Python handlers: sieve step types and remediation handlers in `SieveHandlerRegistry` (section 3.0.3, section 12), and MCP tool handlers in the tool handler registry. It is optional, not one of the required members (section 6.3), so an implementation with no Python handlers may omit it; the reference template (`darnit-hello`) defines it as a documented no-op to show the shape. The framework calls it through `register_implementation_handlers` at the start of every audit and of `darnit list`, and while loading a framework whose steps name a step type not yet registered, whether or not plugin discovery has already run in the process. It MUST be safe to call more than once.

A method named `register_sieve_handlers()` is called at the same points, as well as `register_handlers()` when both exist, for compatibility with plugins written before the hook was standardized (#451). It is not a supported choice for new plugins, and every in-tree plugin uses `register_handlers()`. Registering handlers as a side effect of importing the plugin's module also works, but the framework cannot see it: it cannot tell whether such a plugin has handlers, and a registry reset is not followed by a re-registration.

#### Scenario: Plugin registers through the hook
- **WHEN** an audit, `darnit list`, or a framework load needs an implementation's step types
- **THEN** the framework SHALL call that implementation's `register_handlers()`
- **AND** the step types it registers SHALL be available whether or not plugin discovery had already run in the process

#### Scenario: Plugin written against the old name
- **WHEN** an implementation defines only `register_sieve_handlers()`
- **THEN** the framework SHALL call it at each of the points above, and its step types SHALL be available to the audit

MCP tool handlers are registered by short name for TOML reference:

```python
def register_handlers(self) -> None:
    from darnit.core.handlers import get_handler_registry
    from . import tools

    registry = get_handler_registry()
    registry.set_plugin_context(self.name)

    registry.register_handler("my_audit", tools.my_audit)
    registry.register_handler("my_remediate", tools.my_remediate)

    registry.set_plugin_context(None)
```

TOML can then reference handlers by short name:

```toml
[mcp.tools.my_audit]
handler = "my_audit"  # Short name instead of "my_plugin.tools:my_audit"
```

### 6.5 Function Reference Security

A TOML handler reference may name a Python attribute as `package.module:attribute` instead of a registered short name (Section 6.4):

```toml
[mcp.tools.remediate_community_spec]
handler = "darnit_csl.mcp_tools:remediate_community_spec"
```

Every place that turns such a string into an import SHALL resolve it through one function, `darnit.core.handlers.resolve_module_path`. That covers MCP tool handlers (`ToolRegistry.load_handler`) and handler-registry lookups (`HandlerRegistry.get_handler`). No other code in the framework SHALL call `importlib.import_module` on a configured string.

**Resolution policy**:
- The path SHALL have the form `a.b.c:attr`: exactly one `:`, every dotted module part and the attribute a Python identifier. A relative path (leading `.`), an empty part, a dotted attribute, or any other form is refused.
- The module's top-level package SHALL be `darnit`, or the top-level package of an implementation that discovery loaded from the `darnit.implementations` entry point group (Section 6.2). An implementation `[plugins] allowed` leaves out is not loaded (Section 6.6). The set is read from the entry points' module names (`darnit_csl:register` gives `darnit_csl`), not from a list in code, so an installed third-party implementation is covered and an uninstalled one is not. It is computed once per process with the implementation cache and recomputed when that cache is cleared.
- The policy is checked before any import. A refused module is never imported.

**Failure behavior**:
- A refused path SHALL raise `HandlerImportRefused` (a `ValueError`) whose message names the path and the allowed top-level packages, logged at WARNING. A refusal is an error, never "not found": `HandlerRegistry.get_handler` raises it rather than returning `None`.
- An allowed path whose module or attribute does not exist raises `ImportError` or `AttributeError`. `HandlerRegistry.get_handler` reports that as not found (`None`, with a warning).
- At MCP server start a refused tool handler SHALL NOT be registered, and the server SHALL log an ERROR naming the tool and the refused path. The remaining tools still load.

This policy limits which installed code a configured string can reach. It is not a sandbox: the allowed packages are code the operator installed, and `[mcp.tools]` comes only from an installed framework TOML or an operator-supplied `darnit serve <config.toml>`, never from the audited repository (Section 14).

#### Scenario: Shipped plugin tool by module path
- **WHEN** the community-spec server starts and its TOML names `darnit_csl.mcp_tools:remediate_community_spec`
- **THEN** the tool SHALL load, because `darnit_csl` is the module of the `community-spec` entry point

#### Scenario: Tool handler outside the policy
- **WHEN** an `[mcp.tools]` entry names `os:system`, or a module of a package that is not an installed implementation
- **THEN** the module SHALL NOT be imported, the tool SHALL NOT be registered, and server start SHALL report the refusal at ERROR

### 6.6 Plugin Trust

darnit does not verify plugin signatures or provenance. Installing a package into the environment darnit runs from is the decision to trust its code. Verifying a package before it is installed is the installer's job, for example pip or uv checking PEP 740 attestations, or Sigstore verification of the distribution file.

Operator configuration (Section 14.1) restricts which installed plugins darnit uses with `[plugins] allowed`. It is never read from the audited repository:

```toml
# operator configuration (e.g. ~/.config/darnit/config.toml)
[plugins]
allowed = ["openssf-baseline", "reproducibility"]
```

- Names are entry point names in the `darnit.implementations` and `darnit.frameworks` groups (Section 6.2), which are the implementation and framework names. An empty or absent list allows every installed plugin. The list does not apply to other entry point groups.
- An entry point whose name is not listed SHALL NOT be loaded, so nothing is imported for it. No implementation is registered from it, so its handlers and step types are not registered. Its framework does not resolve by name, including as a composition source, and its package is not an allowed module package (Section 6.5). A package is still imported when one of its other entry points is listed.
- An audit of a framework that is not listed SHALL be refused before the framework's implementation is loaded.
- The list is applied when operator configuration is loaded and again at the start of each audit, so `darnit audit`, `darnit run`, `darnit harness`, `darnit serve`, and the MCP tools honor it. `darnit plan`, `darnit list`, `darnit profiles`, `darnit init`, and `darnit validate` do not read operator configuration and load every installed plugin.
- `allowed` selects plugins by name. It does not authenticate them: any installed package can declare any entry point name.

#### Scenario: Plugin left out of the allow-list
- **WHEN** operator configuration sets `[plugins] allowed = ["hello"]` and another plugin is installed
- **THEN** an audit of `hello` MUST NOT load the other plugin's entry points or register its step types
- **AND** an audit of the other plugin's framework MUST be refused

#### Scenario: Composition source left out of the allow-list
- **WHEN** a framework composes a framework that `[plugins] allowed` leaves out
- **THEN** loading it MUST fail as for a source that is not installed

#### Scenario: Signature settings in operator configuration
- **WHEN** operator configuration sets `[plugins] allow_unsigned` or `[plugins] trusted_publishers`
- **THEN** loading it MUST fail with a message that the key was removed and plugin signatures are not verified (Appendix C)

---

## 7. Context Detection

### 7.1 Context Definition

Interactive context collection for accurate audits:

```toml
[context.maintainers]
type = "list_or_path"
prompt = "Who are the project maintainers?"
hint = "Provide GitHub usernames or path to MAINTAINERS.md"
examples = ["@user1, @user2", "MAINTAINERS.md"]
affects = ["OSPS-GV-01.01", "OSPS-GV-04.01"]
store_as = "governance.maintainers"
auto_detect = false
hint_sources = ["CODEOWNERS", "MAINTAINERS.md"]
allow_sieve_hints = true
validity_days = 365          # optional; see 7.6
```

- `auto_detect = false` marks a **user-judgment key**: its value requires a person's decision. `auto_detect = true` marks an observable key whose value MAY be concluded from a detection that ran to completion.
- `allow_sieve_hints = true` lets detection propose a candidate for a judgment key. It never makes the candidate usable.
- `values` is the key's only vocabulary (enum keys). `examples` are format hints only and SHALL NOT be offered as answers.
- `validity_days` (optional, positive integer) limits how long a confirmation of this key stays valid, measured from its `last_validated` time (7.6).

### 7.2 Context Types

| Type | Description | Example Values |
|------|-------------|----------------|
| `boolean` | True/false | `true`, `false` |
| `string` | Free text | `security@example.com` |
| `enum` | Predefined choices | `bdfl`, `foundation` |
| `list` | Multiple values | `["@user1", "@user2"]` |
| `path` | File path | `MAINTAINERS.md` |
| `list_or_path` | Values or path reference | `["@user1"]` or `CODEOWNERS` |

### 7.3 Context Requirements for Remediation

```toml
[controls."OSPS-GV-04.01".remediation]
handler = "create_codeowners"

[[controls."OSPS-GV-04.01".remediation.requires_context]]
key = "maintainers"
required = true
confidence_threshold = 0.9
prompt_if_auto_detected = true
warning = "GitHub collaborators are not necessarily project maintainers"
```

A requirement is met by the key's standing (7.4): a `confirmed` value is ready (unless it only names one of the key's `hint_sources` files); a `concluded` value is ready unless `prompt_if_auto_detected` is set or its detection confidence is below `confidence_threshold`; a `candidate` or `unknown` key is never ready, and its candidate is shown for review only. `requires_context` decides when to ask up front; it does not limit which keys a template may read (7.11).

### 7.4 Context Value Standing

The framework SHALL resolve project context through one resolver (`darnit.config.context_resolve.resolve_context`) that gives every context key exactly one standing (see `specs/042-candidate-integrity/`):

| Standing | Meaning | Usable |
|----------|---------|--------|
| `confirmed` | A person confirmed this exact value; a confirmation record (7.5) matches the current value and has not lapsed | Yes |
| `concluded` | An `auto_detect = true` key whose detection ran to completion in this run with confidence at or above `[context].auto_accept_confidence` | Yes, for this run only; never persisted |
| `candidate` | A value with an origin (`detector`, `sieve_hint`, `stored_unconfirmed`, `expired_confirmation`, `answer`) that no person has confirmed | No |
| `unknown` | No value | No |

- A judgment key (`auto_detect = false`) SHALL NOT be `concluded` by any detection route, confidence threshold, or framework setting.
- A value stored in `.project/` without a matching confirmation record is a `candidate` with origin `stored_unconfirmed` and the file and field it was read from. It is never silently upgraded to `confirmed`.
- Consumers (control applicability and verification, compliance calculation, remediation inputs, attestations, the harness answer source) SHALL read values only from the resolver's usable mapping: confirmed values plus concluded values of `auto_detect = true` keys. A candidate is shown to a person, labelled unconfirmed with its origin; it is never consumed as the key's value. An unusable key is unverified, and unverified counts as FAIL.

#### Scenario: Detected maintainers are only proposed
- **WHEN** `maintainers` (`auto_detect = false`, `allow_sieve_hints = true`) is detected from MAINTAINERS.md at confidence 0.95
- **THEN** its standing is `candidate` with origin `sieve_hint`, and it is absent from the usable mapping

#### Scenario: Legacy stored value
- **WHEN** `.project/darnit.yaml` has `context.maintainers` and no `confirmations.maintainers`
- **THEN** `maintainers` is a `candidate` with origin `stored_unconfirmed` and location `.project/darnit.yaml:context.maintainers`

### 7.5 Confirmation Records

A confirmation records a person's decision on one key's value: `value_digest`, `confirmed_by`, `confirmed_at`, `last_validated`, optional `expires_at`, and optional `basis` (the candidate value and origin it was based on; absent when the person typed the value).

- **Value digest**: `"sha256:" + sha256(canonical JSON of the normalized value)`, where normalization applies the canonical vocabulary (7.8) and sorts list values whose order is not meaningful (`maintainers`). A record applies only while the digest of the current value equals its `value_digest`.
- **In-repository records** live in `.project/darnit.yaml` under a top-level `confirmations:` map keyed by context key; the confirmed value lives under `context:`. They count as confirmed whether or not the operator trusts the repository: they are the project's own statement.
- **Operator-side records** live in the feature 040 store (`trust/confirmations.json` under the darnit data root) as confirmations with claim `context_value`, `control_id` = the context key, and `evidence_digest` = the value digest; the confirmed value and basis are kept in a sibling `context_bases` section. They apply only to that operator's runs and only for the repository identity they name.
- **Location**: a confirmation is written in-repository when the operator trusts the target repository (14.2) at confirmation time; otherwise operator-side, which requires a repository identity from the operator's target or CI metadata. Nothing is written into a repository the operator does not trust.
- **Precedence**: when both an in-repository and an operator-side record match the current value, the in-repository record is reported.
- Only an explicit confirmation by a person creates a record: the `confirm_project_data` tool (on the person's explicit instruction) and answers a person types into `darnit run` (basis origin `answer`). Answers a coding agent submits to an ActionPlan `collect_context` step and harness answers are used for that run only and are never persisted.

```yaml
# .project/darnit.yaml
context:
  maintainers: ["@alice", "@bob"]
confirmations:
  maintainers:
    value_digest: "sha256:..."
    confirmed_by: "alice"
    confirmed_at: "2026-09-29T15:00:00Z"
    last_validated: "2026-09-29T15:00:00Z"
    expires_at: "2027-09-29T00:00:00Z"     # optional
    basis:                                   # optional
      value: ["@alice", "@bob"]
      origin: {kind: sieve_hint, method: MAINTAINERS.md}
```

#### Scenario: Hand edit
- **WHEN** a confirmed value is edited by hand
- **THEN** the key is a `candidate` (origin `stored_unconfirmed`) and the earlier record is reported as lapsed

### 7.6 Confirmation Lapse

A confirmation lapses at the earliest of its `expires_at` and `last_validated + validity_days` (the key's framework setting). With neither it does not lapse. Unparseable timestamps count as lapsed. A lapsed confirmation makes the key a `candidate` with origin `expired_confirmation` and the previous value; re-confirming updates `last_validated` and keeps a recorded `expires_at` unless a new one is supplied. Operator-local settings (for example `policy.confirmation_expiry_days`, which governs feature 040 claims and feature 041 PASS candidates) SHALL NOT change when a context confirmation lapses.

### 7.7 Detection Fallbacks

A detection step's `value_if_fail` applies only when the step ran to completion and answered negatively (a `FAIL`, or a successful command whose CEL `expr` evaluated false) and no earlier step failed to run. A step that errored (missing tool, timeout, unknown handler) or could not decide (an exit code the step does not declare) produces no value, and later steps still run. The same rule applies to every caller: the context resolver, pending-data questions, and the evidence that contradicts a not-applicable claim (14.3). Release status is never `false` unless a successful platform answer showed no releases; a failing `gh release list` leaves `has_releases` unknown.

#### Scenario: Failing release lookup
- **WHEN** no local release evidence exists and `gh release list` exits non-zero (authorization, rate limit, network, no such repository)
- **THEN** `has_releases` is `unknown`, it is listed as pending data, and release-gated controls are evaluated exactly as if it had never been looked up

### 7.8 Canonical Key Names and Vocabularies

Each context key has one canonical name and one vocabulary, taken from the framework TOML. Stored legacy names and spellings are read as the canonical form (`ci.provider` and bare `provider` read as `ci_provider`; `github_actions` -> `github`, `gitlab_ci` -> `gitlab`, `azure_pipelines` -> `azure`, `bitbucket_pipelines` -> `other`, `unknown` -> no value). The framework writes only canonical names and values. Every read of the CI provider goes through this normalization (`darnit.config.context_keys`), and the framework has one CI detector (`detect_ci_provider`), which returns canonical values.

### 7.9 Reads Never Write; One Writer

- Auditing (every driver), listing pending data, report generation, a remediation preview (plan mode, section 4.2), the remediation context guard in every mode, and the harness collect phase SHALL NOT create, modify, or delete any file in the audited repository.
- `darnit.config.context_writes` is the only code that writes context values and in-repository confirmation records. It writes only `.project/darnit.yaml` (never `.project/project.yaml`), preserves sections and comments it does not change (including feature 040 `controls:` claims), and refuses every write, returning the errors, when `.project/project.yaml` or `.project/darnit.yaml` is present but unparseable or invalid. The loader distinguishes absent, valid, and invalid files (`load_project_config_checked`).
- `init_project_config` (MCP) creates only an empty `.project/darnit.yaml` when `.project/` is absent, and reports instead of overwriting when it is present.
- An applied remediation's `project_update` (written by the remediation executor, section 4.2) and the file-reference sync after a remediation creates a file (`render_reference_update`) write only the dotted paths they target, through the loader's round-trip rendering (`render_project_config_update`): CNCF fields to `.project/project.yaml`, other fields to `.project/darnit.yaml`, preserving comments, ordering, indentation, and fields darnit does not own. An absent `.project/project.yaml` is created with `name` and the targeted fields only. No darnit code replaces a whole project file. The file-reference sync after remediation records only a `project_reference` declared on the step that created the file, only for a file created in this run, and only when the field is empty or already equal (section 4.3). When either file is present but invalid they write nothing: planning the update (`plan_project_update`, used by the `project_update` handler and the remediation's `project_update`) raises with the validation errors (an applied remediation reports `project_update: failed: <errors>`), and the file-reference sync records nothing and reports why.
- An audit reads nothing from a present-but-invalid `.project/` file and reports each validation error in the report's `warnings` (JSON) and as a warning line (Markdown).

### 7.10 Confirmation Tool Contract

The observable payloads of `get_pending_data` and `confirm_project_data` are defined in `specs/042-candidate-integrity/contracts/context-confirmation-tools.md`:

- Baseline pending-data collection may omit a question when every control in its
  selected `affects` mapping is PASS or N/A in a fresh full level-3 audit of
  the same framework and repository trust target. Without such an audit,
  questions remain available. FAIL, WARN, ERROR and pending results keep
  the question available for verification or remediation. Stored unconfirmed
  values remain available for review. Both pending and complete responses
  include `skipped_questions`, with each omitted key, its `affects_controls`
  list, and the reason. An empty list means no questions were omitted.
  Context confirmations may retain unaffected audit results in a separate
  question-collection snapshot with the original audit expiry. Results for
  controls affected by the answered keys are removed. The snapshot is bound
  to the commit, checkout contents, confirmed values and project claims, so
  unrelated edits invalidate it. It is never used as a full audit or as
  evidence for remediation. When a confirmation retains this snapshot, it
  invalidates the full audit cache because the answers can change results.
  The next audit or remediation therefore runs a fresh audit.
  Ready remediations follow the preflight rules
  in section 15.4, even when other context remains unconfirmed.
- `get_pending_data` is read-only. Each question carries its candidate as data (`candidate: {value, origin, digest, label}`, where `digest` is the value digest (7.5) and `label` marks it unconfirmed); the candidate's value appears nowhere else in the response. `command_template` holds placeholders only (`<the person's answer>`, `<candidate digest if the person accepts it>`, `owner=..., repo=...`), never a candidate value or a configuration example. `answer_mapping.value_map["Yes"]` for a candidate is `{"accept_candidates": {"<key>": "<candidate.digest>"}}`, a placeholder the agent fills from the question's `candidate.digest` only after the person answered yes. Every question carries a selector (`ask_user`), so one batch is asked in one round of the client's question tool, which offers at most 4 options and adds a free-text "Other". Enum questions list every allowed value in `allowed_values`; when there are more than 4, the selector offers the first 4 and its question names them all, and any of them can be typed under Other (every allowed value stays reachable). A free-text question's selector offers "Skip for now" and "Answer in chat" and never a value; the answer is typed under Other. A yes/no question's options carry neutral descriptions, and its hint is part of the question. A selector header is at most 12 characters, cut at a word boundary. `examples` appear only as `format_hint`, never as an option. Every question in the batch is returned under `questions`. The response lists `stored_unconfirmed` values with their locations. It leaves out a question when every control it affects is excluded by its `when` clause under the usable values (for example `required_status_checks` once `ci_provider = "none"` is confirmed). The response also carries `procedure`: the ordered steps for collecting the data (show each candidate with its origin, labelled unconfirmed; ask every question, passing `ask_user_batch` verbatim in one round; per-question skip; one `confirm_project_data` call per batch, mapping each answer by `answer_mapping` (Yes/No on a yes/no question is a boolean; No on a candidate, or Other, is the value the person typed), with `accept_candidates` filled only after a yes; call `get_pending_data` again, with the caller's `control_ids`, until `complete`; review `stored_unconfirmed`; summarize). Its calls name only the `owner` and `repo` the caller passed, never ones detected from the checkout's remote (placeholders otherwise), and hold no candidate or detected value. `get_pending_data` takes no `host`, so its `confirm_project_data` call names `host` as a placeholder to fill when the repository is not on github.com (7.10). A `confirm_project_data` result that handled context values on a server with `get_pending_data` ends with the next `get_pending_data` call, named the same way.
- `confirm_project_data` takes a parameter for every context key that the server's bound framework defines, and no other framework's keys (generated from the definitions; an enum parameter accepts only its `values`), plus `accept_candidates` (`{key: candidate digest}`: detection runs again and the current candidate, or a value concluded in this run, is confirmed only if its digest still matches, recording its value and origin as the basis; a mismatch, a key with no candidate, or a key given both an answer and a digest is refused and nothing is written for it), `confirm_stored` and `reject_stored` (review of stored values: a rejected `.project/darnit.yaml` value is deleted; a rejected `.project/project.yaml` value is reported with its file and field and the file is left unchanged), `expires_at` (`{key: date}`), and `owner`, `repo`, `host`, which are required and decide the record location (7.5). `confirm_stored` records a confirmation of the value currently stored for each key (basis: that value, origin `stored_unconfirmed` or `expired_confirmation`). Like a confirmation, a rejection writes to `.project/darnit.yaml` only when the operator trusts the named repository; otherwise it is refused and names the file and field for the person to edit. A value that is one of the free-text selector's labels ("Skip for now", "Answer in chat") or an `answer_mapping` marker (`"SKIP"`, `"ASK_USER_FOR_VALUE"`), alone or inside a list, is not an answer and is refused, since an agent may forward the label its question tool returned. The result names, per key, `confirmed (in-repository)` with the file written or `confirmed (operator-side)`, `rejected`, `edit required: <file>:<field>`, or `refused: <reason>`.
- **Which server exposes it**: each server's `confirm_project_data` covers only the keys of the framework the server is bound to. The OpenSSF Baseline server defines its own (which also carries `confirm_not_applicable` and `confirm_pass_candidate`). Every other framework server that defines context keys and whose TOML does not define a tool named `confirm_project_data` gets a framework-neutral builtin `confirm_project_data` (a framework with no context keys gets none), registered by the factory the same way as `submit_judgment` and `confirm_pass_candidate` (5.4) and bound to that framework's context definitions. It records context values only: the per-key parameters, `accept_candidates`, `confirm_stored`, `reject_stored`, `expires_at`, `owner`, `repo`, `host`, and `local_path`. Claim confirmations and PASS candidates stay on their existing tools.
- Remediation prompts (the preflight and `format_context_prompt`) show a candidate as labelled, unconfirmed data with its origin and digest, name the key's hint source files that exist without parsing values out of them, and hold placeholders only in their commands. The preflight check blocks the run only when every remediable control lacks usable context; otherwise the run proceeds for confirmed controls.

### 7.11 Consumers of Context Values

Every consumer reads context values from the resolver's usable mapping (7.4) and nothing else:

- **Audit applicability** (`when` clauses): this run's filesystem detections of keys that are not judgment keys, then `.project/project.yaml` mapper values, then usable values. The audit runs framework detection only for auto-detectable keys with detection pipelines referenced by selected verification steps' `when` clauses. Concluded values also reach `project.*` in step expressions. Only usable values confirmed in the repository count as repository data for not-applicable claims (14.3).
- **Remediation**: templates and remediation `when` clauses see this run's detections of keys that are not judgment keys, overlaid with usable values. The `context` namespace is guarded: reading a defined context key that has no usable value (by attribute, index, `get`, or membership test) raises `ConfirmationRequired`, so a template `default()` cannot stand in for it, and the same applies to a key named in a handler's `when`. Templates and `when` clauses are evaluated for every handler before any handler runs; a `ConfirmationRequired` becomes that control's result, `confirmation required: <key>`, and nothing is written. This applies whether or not the control lists the key in `requires_context`. Keys that are not context keys render as empty.
- **Tool parameters that are judgment values** have no default. An omitted parameter is taken from confirmed context only; otherwise the tool writes nothing and reports `confirmation required: <key>` (for example `remediate_community_spec`, whose parameters map to the CSL `csl_*` keys).
- **Attestations** carry no context values.
- **Detection helpers** (`collect_auto_context`) return canonical key names, drop a detection of any key its definition marks as a judgment key, and overlay only usable values.

#### Scenario: Unconfirmed security contact in a remediation template
- **WHEN** a remediation template reads `<< context.security_contact | default('security@example.org') >>` and `security_contact` has no usable value
- **THEN** that control's remediation returns `confirmation required: security_contact` and writes nothing

#### Scenario: Question omitted when all affected controls are excluded
- **WHEN** every control that references a context key is excluded by its `when` clause under the usable values (for example `required_status_checks` once `ci_provider = "none"` is confirmed)
- **THEN** `get_pending_data` MUST leave out the question for that key

### 7.12 OpenSSF Security Insights

An OpenSSF Security Insights file is evidence for project context, never a source of it. The context sieve reads the first of `security-insights.yml`, `SECURITY-INSIGHTS.yml`, `.github/security-insights.yml`, and `.gitlab/security-insights.yml` that exists in the repository (read inside the repository, 3.0.4) and proposes `security_contact` and `maintainers` from it. For `security_contact`:

- schema 1.x: the primary `security-contacts` entry of type `email` or `url`, else the first such entry, else `vulnerability-reporting.email-contact`;
- schema 2.x: `project.vulnerability-reporting.contact.email`;
- any other schema version, an unreadable file, or a contact with no email or URL proposes nothing.

For `maintainers`, stored as GitHub handles (`@user`):

- schema 1.x: the entries of `project-lifecycle.core-maintainers`;
- schema 2.x: the `social` link of each `repository.core-team` member (`project.administrators` is not read);
- an entry is read only when it names a GitHub account unambiguously, as `https://github.com/<user>` or `github:<user>`; a name, an email address, a bare `@handle`, or any other link is left out, and handles are deduplicated case-insensitively in file order;
- no entry naming a GitHub account, any other schema version, or an unreadable file proposes nothing.

The maintainers signal has confidence 0.9, below `MAINTAINERS` files. When several files propose the same list in a different order, the origin method names each of them.

Each value is a sieve hint for a judgment key, so it is a `candidate` (7.4) whose origin method names the file by its repository-relative path, and the key's `detect_filter` applies to it. It is never written into the loaded project configuration, never replaces a value stored in `.project/`, and is never usable until a person confirms it. A Security Insights policy link is not imported: `security.policy` names a file in the repository, and the file gives a URL.

#### Scenario: Security Insights contact is proposed
- **WHEN** a repository has no stored `security_contact` and `.github/security-insights.yml` (schema 2.0.0) names `project.vulnerability-reporting.contact.email: security@foobar.dev`
- **THEN** `get_pending_data` offers `security@foobar.dev` as an unconfirmed candidate with origin `sieve_hint` and method `context_sieve (1 signals) from .github/security-insights.yml`, and `security_contact` is absent from the usable mapping

#### Scenario: Security Insights maintainers are proposed
- **WHEN** a repository has no stored `maintainers` and `security-insights.yml` (schema 2.2.0) lists `repository.core-team` members with `social: https://github.com/alicewhite` and `social: https://bsky.com/bobblack`
- **THEN** `get_pending_data` offers `["@alicewhite"]` as an unconfirmed candidate with origin `sieve_hint` and method `context_sieve (1 signals) from security-insights.yml`, and `maintainers` is absent from the usable mapping

#### Scenario: Stored value is kept
- **WHEN** `.project/project.yaml` has `security.contact` and the repository also has a Security Insights file naming a different contact
- **THEN** `security_contact` resolves to the stored value (`confirmed` with a matching record, else `candidate` with origin `stored_unconfirmed`), and the Security Insights contact is not offered

---

## 8. Output Formats

### 8.1 SARIF Generation

The framework generates SARIF 2.1.0 output using metadata from TOML:

| SARIF Field | TOML Source |
|-------------|-------------|
| `rule.id` | Control ID (e.g., `OSPS-AC-03.01`) |
| `rule.name` | `controls.*.name` |
| `rule.shortDescription` | `controls.*.description` |
| `rule.fullDescription` | `controls.*.description` |
| `rule.help.markdown` | `controls.*.help_md` |
| `rule.helpUri` | `controls.*.docs_url` |
| `rule.defaultConfiguration.level` | Derived from `security_severity` |
| `rule.properties.security-severity` | `controls.*.security_severity` |
| `rule.properties.tags` | `controls.*.tags` keys |

### 8.2 Severity Mapping

| security_severity | SARIF level |
|-------------------|-------------|
| >= 9.0 | error |
| >= 7.0 | error |
| >= 4.0 | warning |
| < 4.0 | note |

---

## 9. Sync Enforcement

### 9.1 Schema Validation

All TOML configs MUST validate against the framework schema:
- Required fields present
- Field types correct
- Pass configurations valid

### 9.2 Spec-Implementation Sync

Framework code changes MUST match this specification:
- Built-in pass types implement documented behavior
- TOML schema matches documented structure
- Output formats follow documented mappings

### 9.3 Validation Script

```bash
# Validate sync
uv run python scripts/validate_sync.py

# Exit codes:
# 0 = Pass
# 1 = Critical (blocks merge)
# 2 = Warning
```

---

## Appendix A: Complete Control Example

```toml
[controls."OSPS-AC-03.01"]
name = "PreventDirectCommits"
description = "Prevent direct commits to primary branch"
level = 1
domain = "AC"
security_severity = 8.0
tags = { "branch-protection" = true, "code-review" = true }

help_md = """
Enable branch protection to require pull requests.

**Remediation:**
1. Go to Repository Settings → Branches
2. Add branch protection rule for main/master
3. Enable 'Require a pull request before merging'

**References:**
- [GitHub Branch Protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)
"""
docs_url = "https://baseline.openssf.org/..."

[[controls."OSPS-AC-03.01".passes]]
handler = "exec"
command = ["gh", "api", "/repos/$OWNER/$REPO/branches/$BRANCH/protection"]
pass_exit_codes = [0]
output_format = "json"
expr = 'has(output.json.required_pull_request_reviews)'

[[controls."OSPS-AC-03.01".passes]]
handler = "manual"
steps = ["Verify branch protection in repository settings"]

[controls."OSPS-AC-03.01".remediation]
requires_api = true

[[controls."OSPS-AC-03.01".remediation.handlers]]
handler = "platform_setting"
target = "branch_protection"
require = { require_pull_request = true }
```

---

## Appendix B: Rules Catalog (removed)

The Python rules catalog (`rules/catalog.py`) that once held SARIF rule
metadata was removed. Control metadata (`name`, `description`,
`security_severity`, `help_md`, `docs_url`) is defined only in the framework
TOML, and the SARIF formatter reads it from there (Section 8.1).

---

## 10. Audit Pipeline

### 10.1 Canonical Audit Function

All code that runs sieve-based compliance audits MUST delegate to the canonical `run_sieve_audit()` function in `darnit.tools.audit`. No other module SHALL reimplement the sieve verification loop (iterating controls, constructing `CheckContext`, calling `SieveOrchestrator.verify()`).

Audit entry points that read `origin/HEAD` from a local checkout pass the full default branch name, including any slashes, to `run_sieve_audit()`. They use `main` if Git cannot resolve the remote default branch.

#### Requirement: Single audit pipeline
- **WHEN** a developer (human or LLM) adds a new MCP tool or CLI command that runs compliance audits
- **THEN** it MUST call `run_sieve_audit()` from `darnit.tools.audit`
- **AND** it MUST NOT contain its own `for control in controls: orchestrator.verify(control, context)` loop

#### Requirement: Implementation-specific audit tools delegate
- **WHEN** an implementation package (e.g., `darnit-baseline`) provides its own audit MCP tool
- **THEN** it MUST delegate to `run_sieve_audit()` for the sieve execution
- **AND** it MAY add implementation-specific pre-processing (config loading, tag filtering) and post-processing (attestation, custom formatting)

### 10.2 No Duplicate Utility Functions

A given function signature and purpose MUST NOT appear more than once within the `darnit` framework package. When a utility function is needed in multiple modules, it SHALL be defined in one canonical location and imported elsewhere.

#### Requirement: Identifying duplication
- **WHEN** two functions in `packages/darnit/` have the same name and similar behavior
- **THEN** one SHALL be deleted and callers SHALL import from the canonical location

### 10.3 Single Report Formatter

All audit entry points that produce markdown output SHALL use `format_results_markdown()` from `darnit.tools.audit`. No other module SHALL maintain a separate audit report formatter.

#### Requirement: Report formatter is parameterized
- **WHEN** `format_results_markdown()` is called
- **THEN** it SHALL accept optional `report_title` and `remediation_map` parameters
- **AND** SHALL NOT contain hardcoded implementation-specific control IDs or branding

### 10.4 Audit Result Cache

The canonical `run_sieve_audit()` function SHALL write audit results to a cache file after completing the sieve pipeline. The `remediate_audit_findings()` function SHALL check for cached results before running its own audit, using the cache to skip redundant audit passes.

Cache files are stored in the system temp directory (`$TMPDIR/darnit/<repo-hash>/audit-cache.json`), keyed by a hash of the repository's absolute path. This avoids writing any files into the repository itself.

#### Requirement: Operator-controlled cache lifetime (#192)
- The operator MAY set `[cache] ttl_seconds` to a positive integer in operator configuration (section 14.1); the default SHALL remain 3600 seconds.
- `read_full_audit_cache()` SHALL pass this value to `read_audit_cache()` for every framework, using the same resolved operator configuration that selects the cache store.
- `question_audit()` SHALL use the same resolved operator configuration and TTL for its full-audit and retained pending-data reads. Retaining results SHALL preserve the original audit timestamp.
- A cache SHALL expire when its age exceeds that TTL. The existing version, scope, commit and dirty-state checks SHALL still apply.
- Zero, negative values, booleans and non-integer values SHALL fail operator configuration validation, naming `cache.ttl_seconds`.
- Repository configuration and environment variables SHALL NOT override this setting. Per-control TTL overrides and disabling expiry are not supported.

#### Requirement: Canonical audit writes to cache
- **WHEN** `run_sieve_audit()` completes successfully and was not called with `write_cache=False`
- **THEN** it SHALL call `write_audit_cache()` with the `results`, `summary`, `level`, and `framework` name
- **AND** subsequent calls to `read_audit_cache()` from the same repository SHALL return the cached results (assuming no commit change)
- **AND** audit failure (exception before completing) SHALL NOT write to the cache
- **AND** a post-remediation re-check (`run_sieve_audit(controls=..., write_cache=False)`, section 15.5) SHALL NOT write to the cache

#### Requirement: Only FAIL controls are remediated
- **WHEN** remediation tools consume audit results (cached or fresh)
- **THEN** they SHALL extract only controls with `status == "FAIL"`
- **AND** controls with `status == "WARN"` SHALL NOT be remediated (WARN means automated verification was inconclusive, not that the control is non-compliant)
- **AND** controls with `status == "PASS"` SHALL NOT be remediated

#### Requirement: The cache envelope records the audit's scope
- **WHEN** `write_audit_cache()` is called
- **THEN** the envelope SHALL record `framework` and `level`
- **AND** `run_sieve_audit()` SHALL NOT write the cache for a filtered audit, so a subset of the controls is never stored where a full audit is expected
- **AND** `run_sieve_audit()` SHALL treat an audit as filtered when it has tags, or when its caller passed `controls` without stating `cache_filtered`; a caller that passes the full control set SHALL state `cache_filtered=False`
- **AND** the cache key SHALL be derived in one place (`audit_cache_key()`), used by the writer, the reader and the invalidation

#### Requirement: A cache read may constrain the scope it accepts
- **WHEN** `read_audit_cache()` is called with `expected_framework` or `expected_level`
- **THEN** a mismatch on any supplied expectation SHALL be treated as a cache miss
- **AND** a caller supplying none of them SHALL be unaffected
- **AND** an envelope whose `version` differs from `CACHE_VERSION` SHALL be a miss, since an older envelope may hold a filtered audit

#### Requirement: Unknown working-tree state is a cache miss
- **WHEN** Git cannot determine the working-tree state, whether from a nonzero exit, timeout, or operating-system error
- **THEN** the state SHALL remain unknown rather than being treated as dirty
- **AND** a cache entry written with unknown state, or read while the state is unknown, SHALL be a cache miss

#### Requirement: Remediation consumes cached audit results
- **WHEN** `remediate_audit_findings()` is called
- **THEN** it SHALL read through the store selected by `[stores.cache]`, the same store the audit writes to
- **AND** it SHALL require an unfiltered level-3 `openssf-baseline` cache, matching the audit it would otherwise run
- **WHEN** `read_audit_cache()` returns valid cached results
- **THEN** it SHALL extract failed control IDs from the cached results (entries with `status == "FAIL"`)
- **AND** it SHALL NOT run a redundant audit
- **WHEN** `read_audit_cache()` returns `None` (cache miss)
- **THEN** it SHALL run the sieve audit as normal (existing behavior)
- **AND** it SHALL iterate all remediation categories, letting per-control filtering exclude categories where no controls failed

#### Requirement: Post-remediation cache invalidation
- **WHEN** `remediate_audit_findings()` completes with `dry_run=False` and at least one outcome changed something (section 15.4)
- **THEN** it SHALL expire the cached full audit through the same store and key the cache read uses (`invalidate_full_audit_cache(local_path, framework_name)`), so that a configured `[stores.cache]` is invalidated and not only the default store
- **WHEN** `remediate_audit_findings()` completes with `dry_run=True`
- **THEN** it SHALL NOT invalidate the cache

### 10.5 Framework Contains No Implementation-Specific Code

The darnit framework package SHALL NOT contain code, modules, or string literals specific to any particular compliance implementation.

#### Requirement: No OSPS control IDs in framework
- **WHEN** the `packages/darnit/src/darnit/` source tree is searched
- **THEN** no hardcoded OSPS control ID patterns (e.g., `OSPS-AC-03.01`) SHALL exist in executable code

#### Requirement: No attestation or threat model modules in framework
- **WHEN** the `packages/darnit/src/darnit/` directory listing is checked
- **THEN** `attestation/` and `threat_model/` directories SHALL NOT exist
- **AND** these modules SHALL reside in the implementation package

#### Requirement: Explicit implementation selection
- **WHEN** callers need a compliance implementation
- **THEN** they SHALL use `get_implementation(name)` with an explicit name
- **AND** the name SHALL come from an explicit parameter (the `--framework` option or a tool's framework argument), or `discover_implementations()` to list available options
- **AND** nothing in the audited repository selects the framework (Section 14.4)
- **AND** a framework named by an MCP client, agent or harness state, or tool argument SHALL be a registered name, never a path (Section 14.5)

---

## 11. Locator and Context Integration

### 11.1 use_locator for File Existence Checks

A deterministic handler invocation MAY use `use_locator = true` instead of specifying `files` directly. When `use_locator = true` is set, the framework SHALL use the control's `locator.discover` list as the handler's `files` parameter. Locator file discovery (`discover_files`) resolves candidate files case-exactly on every filesystem.

- If the control has no `locator` configuration, the framework SHALL log a warning and return INCONCLUSIVE
- If both `use_locator = true` and explicit `files` are specified, `files` takes precedence

### 11.2 Auto-derived on_pass from Locator

When a control has a `locator` with `project_path` AND a deterministic `file_exists` handler (or `use_locator = true`), AND the control does NOT have an explicit `on_pass` configuration, the framework SHALL auto-derive an `on_pass.project_update` that sets the `locator.project_path` to the path of the found file.

Explicit `on_pass` configurations always take precedence over auto-derivation.

An audit never applies an `on_pass` update (feature 042, FR-001): when the control passes, the resolved update is reported in the result's evidence as `proposed_project_update` and nothing is written. Writing it is an explicit action (an applied remediation or a person's confirmation).

### 11.3 Template Variable Context References

Template variable substitution SHALL support:
- `${context.<key>}` -- resolves to usable context values (7.4); reading a defined context key without a usable value stops the remediation with "confirmation required" (7.11)
- `${project.<dotted.path>}` — resolves to project configuration values

Unresolved references SHALL be replaced with an empty string and logged at debug level.

### 11.4 Context Informs But Never Overrides Verification

Project context from `.project/` SHALL be used to inform WHERE the sieve looks for evidence (via `locator.project_path`), but SHALL NOT determine WHETHER a control passes. Even when context indicates a file exists, the sieve SHALL still verify through its normal handler pipeline.

## 12. Handler Registry

The framework SHALL provide a handler registry where handlers are registered by name with a phase affinity. Core SHALL register built-in handlers: `file_exists`, `exec`, `gh_api`, `regex`, `pattern`, `llm_eval`, `llm_extract`, `manual`, `manual_steps`, `mcp`, `file_create`, `platform_setting`, `project_update`, `yaml_inject`. Each registration declares its ceiling (section 3.0.1), its `settings` and `expression_names` (section 3.0.3), and, for remediation handlers, plan support (`supports_plan`, section 4.2). Core registers before any plugin, and the registry refuses a plugin registration that would replace a core step type or another plugin's step type (section 3.0.3). Implementations SHALL register domain-specific handlers in their `register_handlers()` hook (section 6.4).

Implementation-registered sieve handlers (non-exhaustive):

| Step type | Registered by | Ceiling |
|-----------|---------------|---------|
| `github_branch_protection` | `darnit-baseline`: the classic-branch-protection + repository-rulesets two-surface check for `OSPS-AC-03.01`, `OSPS-AC-03.02`, `OSPS-QA-03.01`, `OSPS-QA-07.01`; see `specs/032-ruleset-branch-protection/contracts/github-branch-protection-handler.md` | `{pass, fail}` (reads platform settings) |
| `github_workflows_present` | `darnit-baseline`: the first step of `OSPS-BR-01.01` and `OSPS-AC-04.02`; WARN saying there is nothing to audit when `.github/workflows/` holds no `.yml` or `.yaml` file inside the repository and, with `actions = true` (`OSPS-BR-01.01`, whose zizmor audit also reads action definitions), the repository holds no `action.yml` or `action.yaml` outside `.git`; otherwise INCONCLUSIVE (#584) | `{fail}`: it concludes only that WARN, never PASS or FAIL |
| `generate_threat_model` | `darnit-baseline` (remediation, `supports_plan=True`; returns its files as `FileChange`s, section 4.2) | `{}` (a remediation handler, section 3.0.1) |
| `gittuf_verify_policy`, `gittuf_commits_signed` | `darnit-gittuf` | `{pass, fail}` (cryptographic verification) |
| `repro_deps_pinned`, `repro_build_env_declared`, `repro_hermetic_build`, `repro_provenance_exists`, `repro_bit_for_bit` | `darnit-amber` | `{fail}`: they decide from text and file-presence signals, so PASS needs a corpus-backed promotion (section 3.0.1) |
| `repro_witness_attestation` | `darnit-amber` | `{fail}`: a verified runtime-trace attestation can show network access but, until monitor types are allowlisted, cannot show its absence (section 3.0.1, #553) |
| `repro_run_verified` | `darnit-amber` | `{pass, fail}` (cryptographic verification of a `darnit-amber run` record of the audited commit; PASS only for a signer in its `trusted_keys` or `trusted_identities` setting) |
| `csl_llm_if_present` | `darnit-csl` | `{fail}` |

The reproducibility ceilings are part of that framework's own registration, not its package name, so they hold under a rename of the package.

`gittuf_commits_signed` reads git's signature status (`%G?`) for the last five commits. Only `G` (good signature from a valid key) counts as signed; the step passes only when at least one commit was checked and every checked commit is `G`.

- FAIL: `N` (no signature), `B` (bad), `R` (revoked key), `Y` (expired key), `X` (expired signature).
- ERROR, class `evaluation`: `E` (the signature cannot be checked, for example the key is missing), a commit with a `gpgsig` header that git reports as `N` (git cannot check it here, for example an SSH signature without `gpg.ssh.allowedSignersFile`, or no `gpg`), and a status git does not document. The signatures exist but this machine cannot check them: a broken measurement, not evidence either way.
- INCONCLUSIVE: `U` (good signature, unknown validity: nothing on this machine says the key is trusted; for SSH, git reports `U` whenever `gpg.ssh.allowedSignersFile` is set, even to a missing file), and no commits to check.
- A FAIL outweighs an ERROR, and an ERROR outweighs INCONCLUSIVE.

When `git` (for `gittuf_commits_signed`) or `gittuf` (for `gittuf_verify_policy`) is not installed, the step is ERROR, class `missing_tool`.

#### Scenario: Unverifiable commit signature
- **WHEN** a checked commit carries a signature git reports as `E`, for example random bytes in an OpenPGP signature packet
- **THEN** the `gittuf_commits_signed` step MUST be ERROR, class `evaluation`, and MUST NOT pass

#### Scenario: No commits to check
- **WHEN** `gittuf_commits_signed` finds no commits
- **THEN** it MUST be INCONCLUSIVE, never PASS

A handler used in a phase different from its registered affinity SHALL trigger a warning but still execute.

## 13. Persistence Extension Surface

The framework SHALL provide four per-artifact persistence Protocols under `darnit.stores`, alongside the existing extension surfaces `darnit.frameworks` (compliance implementations) and `darnit.question_resolvers` (feature 027). Third-party persistence backends register under Python entry-point groups `darnit.stores.project`, `darnit.stores.attestation`, `darnit.stores.report`, `darnit.stores.cache`. Filesystem-backed default implementations ship in `darnit-core` and reproduce the pre-feature on-disk layout exactly (feature 033); alternative backends are opt-in via operator configuration `[stores.<kind>] backend = "..."` blocks (Section 14). See `specs/033-pluggable-stores/contracts/` for per-Protocol contracts.

## 14. Operator Configuration and Trust Boundary

Design principle: **the audited repository is untrusted input in its entirety, including any configuration it contains.** A repository may supply assertions about itself, which are recorded and reported as its own; it may not change what darnit executes, how steps conclude, or which plugins, servers, integrations, or stores are trusted. See `specs/040-operator-config-trust/` for the full contracts.

### 14.1 Operator configuration

- Tool configuration is owned by the operator (whoever runs darnit) and lives in one user-level file: `$XDG_CONFIG_HOME/darnit/config.toml` (absolute values only) or `~/.config/darnit/config.toml` on Linux and macOS, `%APPDATA%\darnit\config.toml` on Windows. `--operator-config PATH` at launch overrides the location for every driver.
- Precedence: built-in defaults, then operator configuration, then per-run flags. Nothing from the audited repository enters this chain.
- The framework SHALL refuse operator configuration whose resolved path lies inside the audited repository, SHALL reject unknown keys, and SHALL check file permissions (warn by default; refuse in strict mode, which is enabled at launch or by default in CI and can only be turned on, not off, by the file).
- There is no environment variable that grants trust to repository content.
- Every report records the operator configuration source and a digest of its content.
- The `[remediation]` section sets the remediation policy for platform changes (section 15.1).
- The `[execution]` section sets the policy for running the audited project's own code (section 16.2).
- The `[plugins]` section restricts which installed plugins darnit loads (section 6.6).
- The `[cache]` section sets the lifetime of cached full-audit results with `ttl_seconds` (section 10.4), independently of the `[stores.cache]` backend selection.
- The `[llm]` section selects the model the harness calls for `llm_eval` steps. `provider` is `anthropic` (default) or `openai`; any other value is a setup error. `model` is the provider's model name; `openai` has no default model, so `provider = "openai"` without `model` is a setup error. `base_url` is an optional HTTP or HTTPS URL directing model calls to an OpenAI-compatible endpoint (e.g. a local server such as Ollama, LM Studio, or vLLM); it comes strictly from operator configuration, never from the repository or ambient environment. Credentials (username or password) in `base_url` are rejected as a setup error. To prevent ambient environment variables (`OPENAI_BASE_URL` or `ANTHROPIC_BASE_URL`) from redirecting requests away from what the evidence records, the provider is constructed explicitly every time with the configured `base_url` or the provider's hosted default; hosted OpenAI calls use the Responses API regardless of model name, while configured `base_url` OpenAI endpoints use Chat Completions. When `base_url` is configured, the provider API key in the environment is optional, and preflight verifies endpoint reachability (<2s) rather than checking credentials. When `base_url` is omitted, the API key comes from the environment variable for the configured provider (`ANTHROPIC_API_KEY` or `OPENAI_API_KEY`), checked before the audit starts. The report (`llm_calls.provider`) and every model judgment result, whatever its outcome, record the model as `<provider>:<model>` (with `llm_model_version` when returned). Every model judgment result also records the endpoint host in evidence `llm_endpoint`, and whether the endpoint was hosted or local in `llm_endpoint_kind`. The provider and endpoint do not change what a model judgment can conclude (section 3.0.1). `max_cost_usd_per_run` is accepted and not enforced.

#### Scenario: OpenAI provider
- **WHEN** operator configuration has `[llm] provider = "openai"` and `model = "gpt-5"`, `OPENAI_API_KEY` is set and `ANTHROPIC_API_KEY` is not
- **THEN** the harness starts, calls `openai:gpt-5` for model judgments, and records `openai:gpt-5` in the report and in each judgment's evidence

#### Scenario: Local model via base_url
- **WHEN** operator configuration has `[llm] provider = "openai"`, `model = "qwen2.5-coder:1.5b"`, and `base_url = "http://127.0.0.1:11434/v1"`, and neither `OPENAI_API_KEY` nor `ANTHROPIC_API_KEY` is set
- **THEN** the harness verifies reachability of the endpoint, queries the local model without requiring an API key, and records the model, `llm_endpoint = "127.0.0.1:11434"`, and `llm_endpoint_kind = "local"` in each judgment's evidence

#### Scenario: Credentials in base_url
- **WHEN** operator configuration has `[llm] base_url = "http://user:s3cret@127.0.0.1:18799/v1"`
- **THEN** the harness stops before the audit starts with a setup error stating that base_url must not contain credentials

#### Scenario: Unreachable base_url
- **WHEN** operator configuration has `[llm] base_url` set to an unreachable endpoint
- **THEN** the harness stops before the audit starts with a setup error naming the unreachable base_url

#### Scenario: Missing key for the configured provider
- **WHEN** operator configuration has `[llm] provider = "openai"` and `OPENAI_API_KEY` is not set and `base_url` is not set
- **THEN** the harness stops before the audit with a setup error naming `OPENAI_API_KEY` and the provider, even if `ANTHROPIC_API_KEY` is set

### 14.2 Trusted repositories and CI

- The operator lists trusted repositories by canonical identity (`host/namespace/name`). The identity used for a trust decision comes from the operator's audit target or CI metadata, never solely from the checkout's own version-control configuration.
- CI trust is opt-in per rule; the initial rule trusts pushes to the default branch of a listed repository. Pull requests from forks and unrecognized events are never trusted.
- Remediation follows the same rule. `remediate_audit_findings` takes its trust identity from the repository the caller names (`owner`, `repo`, and `host` when not github.com) or from CI metadata, and uses it for the run, its context reads, the pending-context guard (15.4), and the re-check (15.5). Owner and repository detected from the checkout's remote may still address platform calls and label the report; they never decide trust.
- The audit report's pending-context step ("Confirm project context") reads with the identity the audit was given, so answers a person confirmed operator-side for the named repository are not asked for again. An audit that names no repository reads no operator-side answers.

#### Scenario: Remediation of a checkout whose remote names a trusted repository
- **WHEN** the operator trusts a repository, a checkout's origin remote names it, and remediation is called without naming a repository
- **THEN** the run MUST NOT be trusted: a not-applicable claim in the checkout MUST NOT be honored, and its control is remediated like any other failing control

### 14.3 Project assertions

- Project assertions (for example "this control is not applicable, reason X") live in `.project/` (darnit's extension file for anything upstream `.project/` cannot express). Project data that changes a control's applicability is treated as an assertion. For a context value that is only a value confirmed in the repository (7.5): an unconfirmed stored value is a candidate and has no effect (7.4), and a value the operator confirmed operator-side is the operator's decision, not a repository assertion.
- An assertion-backed not-applicable result is **honored** only for a trusted repository with a reason and no contradicting evidence; otherwise it is **pending** (non-compliant until the operator confirms it) or **contradicted** (ignored, with the evidence reported). Controls MAY declare `contradicted_by` evidence in framework TOML or, for an operator custom control, in operator configuration (14.1). Claims are assessed against the audit's effective controls: the framework's plus the operator's custom controls, a custom control replacing a framework control with the same id. The audit and the claim-confirmation tool read the same declaration.
- Confirmations are stored on the operator side, keyed by repository identity, claim, and evidence digest, and lapse on expiry or when the evidence changes. Confirmations of project context values follow Section 7.5 instead.
- Reports and attestations label every assertion-backed N/A as asserted, with the asserter and any confirmer.

#### Scenario: Contradicted claim on an operator custom control
- **WHEN** an operator custom control declares `contradicted_by`, a trusted repository claims it not applicable with a reason, and detection yields the declared value
- **THEN** the claim MUST be `contradicted`, with the evidence reported, and the control evaluated normally
- **AND** the claim-confirmation tool MUST NOT confirm it

### 14.4 Repository-level .baseline.toml

darnit does not read a repository's `.baseline.toml` for anything: no per-control status or reason, no `extends`, no settings, no custom controls, and no other key. Not-applicable claims come only from `.project/` (14.3), the framework is selected only by the `--framework` option or a tool's framework argument (14.5), and tool settings come only from operator configuration (14.1).

- When the file exists in an audited repository, the audit SHALL record exactly one notice, logged at WARNING and listed in the report's `warnings`: the file is ignored, and `darnit config migrate` moves its claims to `.project/darnit.yaml` and prints an operator configuration fragment for its tool settings. Its keys are not listed in `ignored_repository_settings`.
- `darnit config migrate [REPO]` reads the file itself. It writes the per-control status and reason to `.project/darnit.yaml` (keeping an existing claim for the same control unless `--force` is given), prints a proposed operator configuration fragment for the other settings, never writes operator configuration, and never deletes the file.

#### Scenario: Claim in .baseline.toml for a trusted repository
- **WHEN** a repository the operator trusts has a `.baseline.toml` marking a control `status = "n/a"` with a reason
- **THEN** the control MUST be evaluated as if the file were absent, with no assertion
- **AND** the report MUST carry the single notice

#### Scenario: extends in .baseline.toml
- **WHEN** `.baseline.toml` sets `extends` to a registered framework and the run names no framework
- **THEN** the audit MUST NOT use the framework the file names

### 14.5 Framework Selection

A framework is a set of steps darnit runs, so only the operator chooses where one comes from.

- A framework named by an MCP client, agent or harness state (`HarnessState.framework_name`), or a tool argument SHALL be the name of a registered framework (a `darnit.frameworks` entry point, as listed by `darnit list`). A value that reads as a path (it contains `/` or `\`, ends in `.toml`, starts with `.` or `~`, or is absolute) or a name that is not registered SHALL be refused with an error naming the value, before any framework is loaded or any step runs. `run_next_action` and `submit_action_result` refuse such a state as invalid (`Invalid HarnessState: framework_name: ...`), and the audit pipeline refuses a framework name that reads as a path.
- A framework file given by path is accepted only from the operator at launch: `darnit audit --framework PATH`, `darnit plan --framework PATH`, `darnit serve PATH`, and `darnit validate PATH`.
- `darnit audit` and `darnit plan` SHALL refuse a framework file given by path whose resolved location (symbolic links followed) lies inside the repository they audit, as operator configuration there is refused (14.1). `refuse_framework_inside_checkout` is the check; any other caller that loads a framework file by path for an audit applies it first.
- A registered framework is loaded from where its package is installed. Registering one is an installation the operator performs; nothing in the audited repository registers a framework.

#### Scenario: Client names a framework file by path
- **WHEN** `run_next_action` or `submit_action_result` receives a state whose `framework_name` is a path, including one inside the audited repository
- **THEN** the call MUST fail with an error naming `framework_name`
- **AND** no framework file is read and no step runs

#### Scenario: Client names an unregistered framework
- **WHEN** a state's `framework_name` is a name no installed package registers
- **THEN** the call MUST fail with an error listing the registered frameworks

#### Scenario: Operator names a framework file inside the audited repository
- **WHEN** `darnit audit --framework PATH REPO` names a file inside `REPO`
- **THEN** the audit MUST refuse to load it and exit with an error

## 15. Remediation Safety

Remediation is the part of darnit that changes things: files in the repository, `.project/` data, commits and pull requests, and settings on the hosting platform. Constitution Principle II applied to remediation: a damaging change is worse than no change, and a change reported but not made is worse than an honest "not fixed". This section governs what remediation may change, how it shows the change beforehand, and what it may claim afterwards. Features 040 (operator configuration, trust), 041 (result contract, ERROR), and 042 (only usable context values reach remediation, section 7.11) are unchanged by it. See `specs/043-remediation-safety/` for the full contracts.

### 15.1 Remediation Policy

The operator configuration (section 14.1) sets how platform changes are approved, separately for high-impact changes and for other platform changes:

```toml
# operator configuration (e.g. ~/.config/darnit/config.toml)
[remediation]
platform = "prompt"     # prompt | manual | auto
high_impact = "prompt"  # prompt | manual | auto
```

| Field | Values | Default | Governs |
|-------|--------|---------|---------|
| `platform` | `prompt`, `manual`, `auto` | `prompt` | Platform change sets whose target impact is `platform` (section 4.5) |
| `high_impact` | `prompt`, `manual`, `auto` | `prompt` | Change sets whose target impact is `high_impact`: organization-wide settings and repository visibility |

| Value | Behavior |
|-------|----------|
| `prompt` | darnit previews, and writes a change set only when that change set's digest is approved (15.2) |
| `manual` | darnit makes no platform change; the outcome is `manual` with the exact steps for a person |
| `auto` | darnit writes without asking, and records the change and its impact in the outcome |

- The policy comes only from operator configuration. A `[remediation]` setting in the audited repository (`.project/` or any other file) is ignored.
- An absent section means both values are `prompt`. Unknown keys or values stop the run (section 14.1).
- Every `RemediationRun` records the policy in effect and the operator configuration digest; `darnit config show` prints the resolved section.
- Every value still follows the `platform_setting` rules (section 4.5: read first, never weaken, no write when already satisfied, default branch, read back). `auto` removes only the approval step for platform change sets. It never approves an item that requires individual approval because of `safe = false` or because it cannot be previewed (15.3); those need a person's approval under every policy.
- The policy governs only changes the platform lets darnit make. A change with no platform API (organization two-factor enforcement) is `manual` under every policy.

#### Scenario: Policy in the audited repository
- **WHEN** the audited repository's files contain a `[remediation]` setting
- **THEN** it MUST be ignored, and only the operator configuration MUST set the policy

#### Scenario: Manual policy
- **WHEN** the policy for a change set's impact class is `manual`
- **THEN** no platform write MUST occur
- **AND** the outcome MUST be `manual` with the steps

#### Scenario: Auto policy
- **WHEN** the policy for a change set's impact class is `auto` and the remediation is applied
- **THEN** darnit MUST write the change set without an approval digest
- **AND** MUST still read first, plan the minimal non-weakening change, and read back
- **AND** the report MUST state the policy, the change, and its impact notes

#### Scenario: Prompt policy with no person to ask
- **WHEN** the policy is `prompt`, the apply carries no approval for a change set, and no person can be asked (non-interactive, no agent)
- **THEN** nothing MUST be written for that change set
- **AND** the outcome MUST be `needs_approval` with the previewed change set

### 15.2 Digest-Bound Approval

A **digest** is `"sha256:" + hex(sha256(canonical_json(x)))`, with `canonical_json` = `json.dumps(x, sort_keys=True, separators=(",", ":"))`.

- `ChangeSet.digest` covers `{target, observed_digest, operations}`, so it binds the approval to the exact change and to the observed state the change was computed from.
- `PlanItem.digest` covers the plan item and is used to approve a repository step individually (15.3).

A person approves by digest: an apply call carries the approved digests (`approve` on `remediate_audit_findings` and `enable_branch_protection`), or `darnit run` shows each change set and asks on `/dev/tty`. At apply, darnit re-reads the target and re-plans; it writes only when the recomputed digest equals an approved one. Otherwise it writes nothing for that item. The outcome is `unchanged` with reason `stale_preview`, and a new preview is needed, only when some approval matches no change-set or plan-item digest of the run. A change set applied before a later control is planned may first be classified `stale_preview`; once every control has run, if every approval matches a plan-item or change-set digest the run planned or applied, it is reclassified `needs_approval` (nothing was written for it either way). No extra preview pass runs: each exec preview and platform read runs as often as in an apply without approvals. When every approval matches another item of the run, the unapproved change set is `needs_approval`.

- A high-impact change set is applied under `prompt` only when its own digest is approved. An approval of a batch, or of other change sets, never covers it. Its preview lists its `impact_notes` (for example: all code, history, and Actions logs become publicly readable, and existing private forks are detached).
- An apply flag alone (`dry_run = False`) never approves anything. An agent passes only the digests the person approved.
- Approvals are single-use and are recorded only in the run record: `Approval` = `digest`, `approved_by` (the operator identity, feature 040), `approved_at`. Approvals are not confirmations and are never stored in the confirmation store (sections 5.4, 7.5).

**One creation per path.** Within one run, the first control to plan a `create` of a path creates it; a later control that plans the same path gets `none` with reason `created_by_other_control` and `created_by` naming that control, in the preview and in the apply alike (at apply time the file exists, and the later control's `already_exists` is reported the same way), so the two plan items carry the same digest and the preview says what the apply does. The later control's outcome comes from the re-check (15.5). If the creating control's write was refused, the path is not claimed and the later control's `create` goes through.

#### Scenario: Three controls, one new file
- **WHEN** OSPS-DO-03.01, DO-04.01 and DO-05.01 each plan to create `SUPPORT.md` and the file does not exist
- **THEN** the preview MUST list `create SUPPORT.md` under DO-03.01 and `not written (created by OSPS-DO-03.01)` under the other two
- **AND** the apply MUST write the file once, with DO-03.01's content, and report the other two the same way as the preview

#### Scenario: Stale preview
- **WHEN** a person approved a change set's digest and the target's settings changed before the apply
- **THEN** darnit MUST write nothing for that change set
- **AND** the outcome MUST be `unchanged` with reason `stale_preview`

#### Scenario: Approval of another control's item
- **WHEN** an apply under `prompt` carries only the `PlanItem.digest` of one control's item, and an earlier-applied control's change set is not approved
- **THEN** that change set MUST be `needs_approval`, not `unchanged` with `stale_preview`

#### Scenario: Apply without approval under prompt
- **WHEN** the policy is `prompt` and an apply carries no digest for a change set
- **THEN** nothing MUST be written for it and its outcome MUST be `needs_approval`

#### Scenario: High-impact change in a batch
- **WHEN** a batch apply under `prompt` carries approvals for other change sets but not the digest of a high-impact change set
- **THEN** the high-impact change set MUST NOT be applied

### 15.3 Individual Approval

A plan item has `requires_individual_approval = True`, and runs in a batch apply only when its own digest is approved, when:

1. its remediation declares `safe = false` (every step of that remediation), under every policy;
2. it cannot be previewed exactly (`previewable = False`: a handler without plan support, or an exec step without `effects = "working_tree"` and `offline = true`), under every policy;
3. it holds a high-impact change set and the `high_impact` policy is `prompt`.

An item that can change nothing (it is previewable and has no file change, no platform operation, and no command; for example a `manual` step or a `file_create` of a file that already exists) never requires individual approval.

An item that needs individual approval and has none has outcome `needs_approval`, and nothing is written for it. Approval is per control: while any item of a control's remediation needs approval and lacks it, no step of that remediation runs. An item that needs approval only because of rule 3 is also approved by the digests of its change sets, or by a person at the terminal (15.2).

An approval of an item's own digest (listed, or a person's yes at the terminal) also approves its change sets when the item's only actions are those change sets: it is previewable, writes no file, and runs no command (#547). The person saw exactly those change sets, and `PlanItem.digest` covers them, so they are not asked for again under `prompt`. A high-impact change set still needs its own digest. At apply each change set still writes only when its re-planned digest matches.

#### Scenario: One approval for a platform-only step
- **WHEN** a remediation with `safe = false` has one `platform_setting` step that is not high-impact, the policy is `prompt`, and a person approves the step at the terminal
- **THEN** its change set MUST be applied without asking again

#### Scenario: Unsafe remediation in a batch
- **WHEN** a batch apply includes a remediation with `safe = false` and its `PlanItem.digest` was not approved
- **THEN** it MUST NOT be applied, under every policy including `auto`

### 15.4 Remediation Outcomes

Each control in an apply has exactly one `RemediationOutcome`:

| `kind` | Meaning |
|--------|---------|
| `fixed` | Something changed and the re-check (15.5) passes |
| `changed_not_passing` | Something changed and the re-check does not pass |
| `changed_not_verified` | Something changed and the re-check could not run or ended ERROR |
| `unchanged` | Nothing changed, with the reason (`already_exists`, `satisfied_by` already or ruleset, `user_changes_present`, `when_not_met`, `stale_preview`) |
| `needs_approval` | An approval is required (15.2, 15.3); carries the previewed change |
| `needs_confirmation` | A context value is not usable: `confirmation required: <key>` (section 7.11) |
| `manual` | darnit made no change and reports the steps (manual-only remediation, `manual` policy, unsupported platform) |
| `error` | A step failed; carries the feature 041 `error.class` and `cause`, and lists any partial changes |

Transitions (apply mode):

```text
plan -> [confirmation missing]            -> needs_confirmation
     -> [manual only / policy manual]     -> manual
     -> [needs approval, none given]      -> needs_approval
     -> [stale digest]                    -> unchanged (reason: stale_preview)
     -> [no operations, no file changes]  -> unchanged (reason from FileChange/ChangeSet)
     -> apply -> [any step error]         -> error (partial changes listed)
              -> recheck -> PASS          -> fixed
                         -> not PASS      -> changed_not_passing
                         -> could not run -> changed_not_verified
```

- A `fixed`, `changed_not_passing`, or `changed_not_verified` outcome lists the files it wrote and each file it kept because of uncommitted user changes (`action = "none"`, `reason = "user_changes_present"`), so an apply that wrote some files and kept others reports the conflict (4.2).
- Only a definite success with a non-empty change counts as changed. INCONCLUSIVE, ERROR, a step that did not run, and `action = "none"` never count as success.
- The run summary (counts per `kind`) is derived from the outcomes. The Markdown and JSON reports, and every downstream decision (whether to commit or open a pull request), are derived from the outcomes, never from matching symbols or words in output text.
- A `changed_not_passing` outcome whose re-check is `PENDING` carries `pending_kind`, equal to the re-check's `pending.kind`: `llm_judgment` (the changed content awaits a model judgment) or `confirmation` (it is a PASS candidate awaiting the operator's confirmation). No other outcome carries it, and a re-check FAIL or WARN carries none. `pending_kind` is information about what the control awaits: the outcome stays non-compliant, counts as changed for the gates (15.7), and the set of kinds is unchanged.
- If the check for unconfirmed project context cannot complete, remediation does not run and the call returns the error. The preflight check and tool guard allow ready remediations to proceed: ready controls preview and apply with platform requests planned for them, while controls requiring unconfirmed context report `needs_confirmation`; the run blocks only when every failing control lacks context (#767).
- The check for unconfirmed project context reads confirmations for the repository the caller named (14.2), including operator-side ones, so an untrusted repository whose context the operator confirmed can be remediated. With no repository named, operator-side confirmations are not read.

**`RemediationRun`** (one per preview or apply):

| Field | Description |
|-------|-------------|
| `run_id` | ULID |
| `repository` | Canonical repository identity (feature 040) |
| `mode` | `preview` or `apply` |
| `policy` | The resolved `[remediation]` policy |
| `operator_config_digest` | Digest of the operator configuration |
| `approvals` | `Approval`s used by this run |
| `plan` | `PlanItem`s |
| `outcomes` | `RemediationOutcome`s (apply only) |
| `summary` | Counts per outcome kind, derived from `outcomes` |
| `awaiting` | `{"llm_judgment": [...], "confirmation": [...]}`: control ids of outcomes by `pending_kind`, sorted, derived from `outcomes`; a key with no ids is omitted, and a preview has `{}` |

**Reports** (Markdown and JSON) show, per control: the outcome `kind`, the files changed, platform fields `before -> after`, the re-check status, and the reason and error; per run: the policy, the operator configuration digest, the approvals (digest, by, at), the run id, and the summary counts. A preview of a high-impact change lists its impact notes. `remediate_audit_findings` returns the Markdown report followed by a fenced JSON block holding the `RemediationRun` (a preview carries `plan` with every digest, `previewable`, and `requires_individual_approval`; an apply carries `outcomes`, `summary`, and `awaiting`). To keep the output within MCP client limits, file contents in `file_changes` are omitted from the fenced JSON block (keeping `path`, `action`, `reason`, `ignored`, `before_digest`, and `after_digest`). An outcome with `pending_kind` adds an "Awaiting" line (a model judgment, or the operator's confirmation of a PASS candidate). When `awaiting` is not empty, the Markdown report ends with a "Next steps" section that names those control ids and the tools to call (section 15.9); its text comes from `darnit.server.procedures` and holds no evidence.

#### Scenario: File already exists
- **WHEN** the only step of a control's remediation is a `file_create` whose file already exists
- **THEN** the outcome MUST be `unchanged` with reason `already_exists`, never `fixed`

#### Scenario: Handler result is not a definite success
- **WHEN** a remediation step returns INCONCLUSIVE or ERROR, or does not run
- **THEN** the step MUST NOT count as a change or as a success

#### Scenario: Changed document awaits a judgment
- **WHEN** remediation writes a document and the re-check of its control is `PENDING` with `pending.kind = "llm_judgment"`
- **THEN** the outcome MUST be `changed_not_passing` with `pending_kind = "llm_judgment"`, and the run's `awaiting.llm_judgment` MUST list the control
- **AND** the control MUST count as non-compliant and as changed for the commit and pull request gates

#### Scenario: Re-check WARN carries no pending kind
- **WHEN** a remediation changed a file and the re-check of its control is WARN
- **THEN** the outcome MUST be `changed_not_passing` without `pending_kind`

#### Scenario: Context guard cannot complete
- **WHEN** the check for unconfirmed project context raises or cannot complete
- **THEN** remediation MUST NOT run and the error MUST be returned

#### Scenario: Context confirmed operator-side for an untrusted repository
- **WHEN** the caller names an untrusted repository and the operator confirmed every pending context key operator-side for it
- **THEN** the context guard MUST NOT stop remediation

### 15.5 Re-check

After an apply that changed something, darnit re-checks the affected controls with `run_sieve_audit(controls=<affected>, write_cache=False)`: a subset audit through the canonical pipeline (section 10.1) that does not write the audit cache (section 10.4). The sieve is unchanged. A re-check PASS gives `fixed`; FAIL, WARN, or PENDING (including a PASS candidate) gives `changed_not_passing`, and a PENDING re-check's `pending.kind` is carried on the outcome as `pending_kind` (15.4) (a PENDING re-check without a `pending.kind` of `llm_judgment` or `confirmation` gives `changed_not_verified` with an `evaluation` error); ERROR, or a re-check that could not run, gives `changed_not_verified` with the error. A control whose remediation changed nothing is not re-checked and is never `fixed`.

#### Scenario: Changed but still failing
- **WHEN** a remediation changed a file and the re-check of its control is FAIL
- **THEN** the outcome MUST be `changed_not_passing` with the re-check result

#### Scenario: Re-check lookup fails
- **WHEN** the re-check needs a platform lookup that fails
- **THEN** the outcome MUST be `changed_not_verified` with the error, not `fixed`

#### Scenario: Re-check leaves the audit cache unchanged
- **WHEN** a re-check runs
- **THEN** the full-audit cache file MUST be byte-identical before and after

### 15.6 Run Manifest

Every apply records a run manifest operator-side at `user_data_root()/remediation/<repository-identity>/<run_id>.json`, mode 0600. A manifest path inside the checkout is refused. A preview writes no manifest.

`<repository-identity>` is the canonical identity of the repository the caller names (`owner`, `repo`, and `host`, which defaults to github.com), else of the checkout's `origin` remote, else a stable local identity derived from the checkout's real path. It names records only and is never a basis for trust. Every tool that writes or reads a run computes it the same way from the same arguments, so a run applied for a named repository is found by any tool named the same way, on a checkout with or without a remote.

| Field | Description |
|-------|-------------|
| `run_id`, `repository`, `created_at` | |
| `files` | `[{path, after_digest}]` for every file the executor wrote, less any a failed exec step changed afterwards (4.4) |
| `change_sets` | Digests of the change sets applied |
| `branch` | Remediation branch, if one was created |
| `base`, `base_commit` | The ref a pull request from `branch` targets, and the commit it pointed to, recorded when the branch is created or switched to; a run that moves to another branch replaces both (empty when the base cannot be resolved) |
| `commit` | Set by the commit tool |

The manifest is the only record of which files remediation wrote; the git tools read it (15.7).

### 15.7 Version-Control Rules

The git tools `create_remediation_branch`, `commit_remediation_changes`, and `create_remediation_pr` take `run_id` (default `None`: the latest run for the repository) and the optional `owner`, `repo`, and `host` that name it.

- **Refused states.** When any git step is requested, darnit checks the repository before applying any remediation and stops with nothing changed on a detached HEAD, a merge in progress (`MERGE_HEAD`), a rebase in progress (`rebase-merge`, `rebase-apply`), an existing remediation branch with a commit beyond its base that lacks the `Darnit-Remediation-Run` trailer, or a dirty working tree when switching to an existing branch. When a pull request is requested, it also stops when the pull request's head would be `main`, `master`, or the pull request base branch itself (for example `develop` checked out with no branch name, when the remote's default branch is `develop`), when the pull request base cannot be determined, or when the history the remediation branch starts from (HEAD for a new branch, the branch itself for an existing one) holds a commit without the trailer that is not on the pull request base (for example a local branch, or a `main` with unpushed commits): the pull request would carry work remediation did not make, so the pull request tool would refuse after the commit.
- **No stash.** Remediation never stashes, drops a stash, discards, or overwrites the user's uncommitted changes. A new branch is created with `git checkout -b` from HEAD; the user's uncommitted changes stay in the working tree untouched. Switching to an existing branch requires a clean tree.
- **Manifest-only commits.** `commit_remediation_changes` stages only the run manifest's files, with explicit pathspecs, and only those whose current content digest equals the manifest's `after_digest`; a file edited after remediation wrote it is a conflict and is not committed. Ignored files are never staged. `add_all` does not exist.
- **Trailer.** Every remediation commit message carries `Darnit-Remediation-Run: <run_id>`. The response lists every committed file, and the commit is recorded in the manifest. Everything the commit tool reads that can fail is read before `git commit`, and the commit is recorded in the manifest right after it, before any other step; a failure after `git commit` is reported with the commit's id, never as "Nothing was committed".
- **Push.** `create_remediation_pr` pushes only the remediation branch, and refuses before pushing when that branch is the pull request base branch itself. Unless a base branch is passed, it targets the branch named by the `base` recorded in the run manifest; without a recorded base it resolves the base as at branch creation (the remote's default branch, then `main`, `master`). It checks and lists the branch's commits against the merge base of the branch and the base ref as it is now, so a branch rebased onto a newer base carries only its own commits; only when the recorded base ref cannot be resolved does it use the recorded `base_commit`. The branch must contain the run's commit, or a rebased copy of it with the same patch (`git cherry`); otherwise nothing is pushed.
- **Gates.** Commit and pull request steps run only when at least one outcome changed files (15.4).

#### Scenario: Unrelated work in progress
- **WHEN** the working tree has a modified tracked file, an untracked `.env`, and a stash, and remediation creates a branch, commits, and opens a pull request
- **THEN** the commit MUST contain exactly the manifest's files
- **AND** the modified file and `.env` MUST remain uncommitted and byte-identical, and the stash list MUST be unchanged

#### Scenario: Pull request after a rebase onto a newer base
- **WHEN** the remediation branch was created at C0, the base advanced by C1..C3 without the trailer, and the user rebased the branch onto it
- **THEN** `create_remediation_pr` MUST open the pull request against the recorded base's branch
- **AND** it MUST list only the remediation commits, not C1..C3

#### Scenario: Pull request from history that is not on the base
- **WHEN** remediation is asked to create a branch, commit, and open a pull request, and HEAD holds a commit without the trailer that is not on the pull request base
- **THEN** darnit MUST stop before applying any remediation or creating the branch, and explain why

#### Scenario: Unsafe repository state
- **WHEN** a git step is requested on a detached HEAD, during a merge or rebase, or with an existing branch holding a commit without the trailer
- **THEN** darnit MUST stop before changing anything and explain why

### 15.8 Entry Points

Every writer goes through the executor, the platform engine, and the run manifest; there is no second write path.

| Entry point | Behavior |
|-------------|----------|
| `remediate_audit_findings` | `dry_run = True` by default (preview); `approve: list[str] \| None` carries approved digests; returns the run id and the `RemediationRun` (15.4) |
| `enable_branch_protection` | Thin wrapper over the platform engine (section 4.5); `dry_run = True`, `branch = None`, `approve` |
| `create_remediation_branch`, `commit_remediation_changes`, `create_remediation_pr` | `run_id`; rules of 15.7 |
| `remediate_community_spec` (darnit-csl) | `dry_run = True` by default; its README edit is a `FileChange` in the preview and the manifest; `approve` carries the digests of individually approved items (CSL-02.01 and CSL-03.01 are `safe = false` because they replace an existing document) |
| `create_security_policy` | Writes through the executor and the manifest; keeps its explicit-create semantics |
| `generate_threat_model` | Without `output_path`, returns the threat model and writes nothing. With `output_path`, the call is the request to write (explicit-create semantics, as for `create_security_policy`): the path must be repository-relative, without `..` or `.git` (normalized like a `FileChange` path) and inside the repository after `realpath`, else nothing is written. The files are written through the executor as `file_create` steps, recorded in the run manifest (so the git tools commit them), and the response names the run id. A missing file is created; an existing file is replaced only when git tracks it and it has no uncommitted changes, and is otherwise left as it is and reported |
| `darnit run` | Previews by default; creates or changes files, or platform settings, only with `--apply` (FR-027). In an apply, platform changes follow the policy; under `prompt` with a terminal it asks on `/dev/tty`, otherwise the outcome is `needs_approval`. A plan item that requires individual approval (15.3) is shown on `/dev/tty` with its files (the full content of a created file; for a modified file, a unified diff of the current file against the resulting content, or the full resulting content when the current file cannot be read; never truncated, and escaped to printable ASCII, with lines split only at `\n`, every other line ending or separator (`\r`, form feed, `\x1c`, U+2028) shown escaped, and a missing final newline marked `\ No newline at end of file`, so a change only in whitespace or line endings is never an empty diff), commands, change sets, the reason it needs approval, and its `PlanItem.digest`, and runs only on the person's yes; with no terminal it ends as `needs_approval`. In preview and apply, its summary says why a control's remediation did nothing (`not done: confirmation required: <key>`) and lists the steps of each `manual` handler (15.4; #1227) |
| Skills (`darnit-remediate`, `darnit-comply`) | Show the preview with before/after fields, impact notes, and digests; pass back only the digests the person approved; never pass `dry_run = false` as a substitute for approval. After an apply, `darnit-comply` follows 15.9; `darnit-audit` ends with the confirmation step of 15.9 |

The `confirm_*` tools are unchanged; approvals are not confirmations. Audit results and the attestation predicate are unchanged.

#### Scenario: Threat model output path outside the repository
- **WHEN** `generate_threat_model` is called with an `output_path` that is absolute, leaves the repository through `..`, is inside `.git`, or resolves outside the repository through a symbolic link
- **THEN** nothing MUST be written and the response MUST say why

#### Scenario: Threat model over a file with uncommitted changes
- **WHEN** `generate_threat_model` is called with an `output_path` whose file, or one of the files written beside it, has uncommitted changes
- **THEN** that file MUST NOT be written, and the response MUST name it with `user_changes_present`

#### Scenario: darnit run without --apply
- **WHEN** `darnit run` remediates failing controls and `--apply` is not given
- **THEN** no repository file, platform setting, or run manifest MUST change
- **AND** the output MUST list the planned changes and say that `--apply` writes them

#### Scenario: darnit run asks for an individually approved item
- **WHEN** `darnit run --apply` reaches a plan item that requires individual approval and a terminal is available
- **THEN** it MUST show the item and its digest on `/dev/tty` and run the control's remediation only if the person says yes
- **AND** an approved item MUST be recorded as an `Approval` (digest, by, at); a refusal, or no terminal, MUST leave the control `needs_approval` with nothing written

#### Scenario: A change only in line endings is shown
- **WHEN** a plan item that requires individual approval changes only line endings (CRLF to LF), the final newline, or a line separator character such as U+2028
- **THEN** the text shown on `/dev/tty` MUST show that change, escaped

#### Scenario: A change deep in a modified file is shown
- **WHEN** a plan item that requires individual approval modifies a long file (for example one line deep in an 80-line workflow)
- **THEN** the text shown on `/dev/tty` MUST include that changed line

### 15.9 After Remediation: Judge and Confirm

A document remediation writes is judged and confirmed like any other document (section 5.4): its re-check is at most `PENDING`, and it passes only when a model judgment makes it a PASS candidate and the operator confirms that candidate. No check regains authority to conclude PASS for document content, and darnit having written a document is never a reason to confirm it.

The comply flow runs, in order:

1. Apply the approved remediation (15.2, 15.4).
2. Improve the generated files, if the agent does.
3. Judge: `get_judgment_requests` without `control_ids`, following its procedure. Judging comes after step 2 because an edit changes the evidence digest and makes an earlier candidate stale; unfiltered, it also re-judges candidates the edits made stale, not only the controls in `awaiting.llm_judgment`. A control the agent received a finding for in this run is not judged again unless its files changed after the finding; the finding is kept for the report, because a finding is not stored (5.4).
4. Confirm: `get_pass_candidates` with the repository and the apply's `run_id`, following its procedure.
5. Final audit.
6. Commit and pull request (15.7), so the pull request's before and after reflect the confirmed state.

The audit flow (`darnit-audit`) ends with step 4 after its judgments.

The confirmation step (`confirmation_procedure` in `darnit.server.procedures`, returned by `get_pass_candidates`):

- Show every candidate before asking: control and title, what it requires, the files, the reasoning, and each cited passage verbatim, labelled as a PASS candidate that is not compliant until confirmed.
- For an entry with a `remediation` block, say that darnit's remediation wrote the document, whether it was edited afterwards (and by the agent, if the agent edited it), and that the judgment being confirmed is the agent's own; ask whether the document reflects the project's actual practice, not whether the text reads well.
- Ask one question per candidate (`ask_user_batch`); never pre-fill, recommend, or offer to confirm all.
- If the person answered "Confirm" for at least one candidate, call `confirm_pass_candidate` once, with only those controls. Silence, "Skip for now", "Do not confirm", a run with no person to ask, or an instruction that names no candidate the person was shown confirms nothing. A single answer naming several candidates the person was shown counts for each one named.
- Tell the person what was confirmed, declined, and skipped, and that confirmations are recorded for them on this machine only: an audit elsewhere (CI, another maintainer) shows those controls `PENDING` until confirmed there.

The final report lists separately: controls that pass; controls awaiting the person's confirmation; controls awaiting a judgment, with why; controls the model judged in this run as not meeting the requirement, with the finding; and the rest.

#### Scenario: Remediated document confirmed by the operator
- **WHEN** remediation writes a document, the agent judges it as meeting its control with verified citations, and the operator answers "Confirm" for that candidate
- **THEN** the final audit MUST report the control PASS with authority `asserted` and `concluded_by = "confirmation"`

#### Scenario: No person to ask
- **WHEN** the comply flow reaches the confirmation step and no person can answer
- **THEN** no candidate MUST be confirmed, and the report MUST list each candidate as awaiting confirmation

#### Scenario: Blanket instruction
- **WHEN** the person tells the agent to confirm everything without being shown the candidates
- **THEN** the agent MUST show each candidate and ask about each, and MUST NOT confirm a candidate the person did not name

#### Scenario: Generated document judged as not meeting its control
- **WHEN** the agent judges a generated document as not meeting its control (for example because it still holds template placeholders)
- **THEN** no candidate MUST be offered for it, and the final report MUST list the control with the finding

## 16. Project Code Execution

Some evidence can only be collected by running the audited project's own code, for example re-running an experiment to check that it reproduces. That code is untrusted input (section 14). This section governs the one core gate every such run is meant to go through, `darnit.execution.run_execution` (#824). The section does not cover two things:

- `exec` verification steps (3.3) and `exec` remediation steps (4.4), which run commands chosen by framework or operator configuration.
- Remediation approval (15).

The gate is a Python API for plugin code. No plugin, `darnit run`, ActionPlan MCP tool, or harness calls it yet.

### 16.0 Trust Boundary and Status

- **Trusted:** the caller (plugin code, or a darnit driver) is in-process code. It builds the request and chooses the approver and the runner.
- **Untrusted:** the audited repository (its files, its `.git`, its configuration) and MCP clients. Neither can supply a request, a plan, an approver, or an approval.
- **What `channel` means.** An approver's `channel` is a declaration by the trusted code that supplies it, not proof that a person answered. The terminal channel shows that the prompt went to the terminal. It does not show who answered: anyone who can type at that terminal, or drive it through a pseudo-terminal in the same account, can answer it. Separating the approver from such an agent needs an operating-system boundary, such as another user or another device.
- **Status:**
  - The gate, its policy, its records, and its preparation are implemented.
  - **No runner ships yet.** The rules for the child process in 16.4 step 6 are obligations on a runner. Core passes the runner exactly what those rules allow, but does not enforce what the runner does with it.
  - No driver calls the gate yet.

### 16.1 Planned Execution

A plugin describes a run as an `ExecutionRequest`:

| Field | Meaning |
|-------|---------|
| `requested_by` | Who asks (plugin and operation), shown to the person who approves |
| `argv` | The command as an argument list; no shell is implied |
| `target` | `host` (this machine, not isolated) or `container` with `image` named by digest (`name@sha256:<64 hex>`; a tag is refused) and `network` (`none` by default, or `default`) |
| `workdir` | Repository-relative directory in the commit (`.` by default) |
| `env` | The complete environment of the child; nothing is inherited |
| `timeout_s` | 1 to 86400 seconds |
| `commit` | Full object id to run; `HEAD` of the checkout when absent |

Unknown fields are refused. The gate makes an `ExecutionPlan`, which adds:

- the canonical repository identity
- the commit, resolved to its full id
- `profile`, the version of the fixed rules in 16.4

`ExecutionPlan.digest` is the section 15.2 digest of the plan without the digest. A change to any field, or to the repository, commit, or profile, therefore needs a new approval.

### 16.2 Execution Policy

```toml
# operator configuration
[execution]
container = "prompt"  # prompt | manual | auto
host = "prompt"       # prompt | manual
```

| Value | Behavior |
|-------|----------|
| `prompt` | Runs a plan only when a person approves it at a terminal (16.3) |
| `manual` | Runs nothing; the outcome is `manual` with the plan |
| `auto` | Containers only: runs without asking, and the record names the policy as the approver |

- The policy comes only from operator configuration. An `[execution]` setting in the audited repository is ignored.
- An absent section means `prompt` for both. Unknown keys or values stop the run (section 14.1). `host = "auto"` is an invalid value.
- A container policy never covers host execution.

### 16.3 Approval

- Under `prompt`, only an approver on the `terminal` channel can approve (`TerminalApprover.approve_execution`). It is asked once for each plan, and every call to the gate asks again. The channel is the caller's declaration (16.0).
  - It shows the whole plan: requester, repository, commit, host or image and network, working directory, each argument, each environment variable, timeout, and digest. Every string is escaped to printable ASCII.
  - Only `y` or `yes` approves. An approver that answers anything else, fails, or is on another channel has not approved, and the outcome is `needs_approval`.
- A digest is not an approval. Holding a digest proves only that the caller saw the plan, so no digest list is accepted. `expected_digest` (the digest a person was shown earlier) only detects that the plan has changed, giving outcome `stale`.
- Each gate call decides exactly one plan, and an approval of one plan never covers another. So host execution, which has no `auto`, is never approved in a batch.
- An approval is recorded as a section 15.2 `Approval` (digest, the operator identity, time) with its channel: `terminal` or `policy_auto`.
- **One approved snapshot.**
  - The gate serializes the plan once and never shares that snapshot.
  - The approver, the record, the runner, and the caller each get their own copy, so none can change what another sees.
  - An approver whose copy changed while it was shown has not approved, and the outcome is `refused`.
  - The record's copy and the runner's copy are each checked against the approved digest just before use. A mismatch runs nothing.
  - Plans and requests are frozen, so a field cannot be reassigned.

### 16.4 Preparation and Run

The gate takes these steps in order. Any failure before step 6 runs nothing.

1. **Plan.** Resolve the commit. The only git reads are `rev-parse --verify` and `cat-file --batch`.
   - **The git program** comes only from an absolute `PATH` entry. The current directory is never searched (Windows searches it first by default). A candidate inside the checkout is skipped, whether it is inside as written or only once links are resolved. On Windows only `git.exe` is accepted. The resolved path is what runs.
   - **Settings on every git call:**
     - `-c core.fsmonitor=false`
     - `GIT_ALLOW_PROTOCOL` set to the empty list, which allows no transport. It overrides the checkout's `protocol.<name>.allow` and is checked before an external remote helper starts. `-c protocol.allow=never` stays as a second layer.
     - `GIT_NO_LAZY_FETCH=1`
     - `GIT_NO_REPLACE_OBJECTS=1`
     - every inherited `GIT_*` variable removed
   - **On a missing object in a partial clone:**
     - Git 2.45 and later honour `GIT_NO_LAZY_FETCH` and start no fetch.
     - Older git is expected, from git's source, to start a child `git fetch`, which inherits the empty protocol list and stops at its transport check, so the object stays missing and the export is refused. This is not tested: only git 2.49 was.
   - With these settings, git configuration from the checkout starts no fsmonitor, filter, hook, transport, or remote helper, and no replace ref or caller environment changes what is read.
2. **Check before asking.** Refuse when the plan is `stale`, or when no runner for the plan's target is given. The output directory is optional; without one the runner gets none. When the caller gives one, also refuse when it:
   - is missing
   - is not empty
   - lies inside the checkout
   - contains the checkout

   Each test is made on the path as written and once links are resolved. A directory that contains the checkout would expose its `.git` to the code.
3. **Approve** under the policy (16.2, 16.3).
4. **Record.** Write the operator-side record with state `started` (16.5). If it cannot be written, nothing runs.
5. **Export.** Write the commit's files into a new directory outside the checkout, from objects whose content matches their id under the repository's object format. The working tree, the index, and `.git` are not used.
   - A tree that cannot be reproduced exactly and safely is refused. That covers:
     - a submodule
     - an unknown mode
     - a symbolic link whose target is absolute, contains `\` or `:`, or leaves the tree, on every platform, so a commit's links export the same way everywhere
     - a name that is empty, `.`, `..`, or contains `\`
     - a name that folds to `.git`, or starts with `git~` in any case
     - on Windows, a name containing `:` or ending in a dot or space
     - two names that collide on the local file system, including through a short-name alias
   - A missing working directory is refused as well.
   - The output directory checks of step 2 are made again here, just before the run. A failure records `failed` and runs nothing. A path that cannot be resolved, including a link loop, fails the check.
   - Failing to create the export directory, write a file, or read an object is an `error` with a `failed` record. Nothing runs.
   - **TOCTOU limit:** the caller owns the output directory. A change between this last check and the runner starting is not prevented. Core ownership of that directory and mount enforcement belong to the runners.
6. **Run.** Pass the runner a copy of the approved plan, checked against the approved digest, together with the exported files, `env`, the timeout, and the output directory, if any, as resolved by the last check. **A runner MUST:**
   - give the child exactly `env`, inheriting nothing
   - give it the exported files as its only input from the repository
   - let it write only to the output directory, besides the export
   - never write to the checkout

   No runner ships yet (16.0), so these are obligations on future runners, not something core enforces today. The export is discarded afterwards. A failure to remove it is logged and does not affect the record.

### 16.5 Outcomes and Records

| `kind` | Meaning |
|--------|---------|
| `executed` | The command ran. The outcome has the exit status or timeout, and the caller gets standard output and error |
| `needs_approval` | Nothing ran. The plan needs a person's approval at a terminal |
| `manual` | Nothing ran. The policy is `manual` |
| `stale` | Nothing ran. The plan differs from the one shown |
| `refused` | Nothing ran. The request cannot be planned, is refused before asking, or the plan shown changed during approval |
| `error` | Preparation failed after approval, or a copy of the plan did not match the approved digest, so nothing ran; or the runner failed; or the record could not be written (the reason says when it was left `started`) |

The exit status is evidence. It never concludes a control by itself (section 3.0).

**The record.** Every approved run has a record under the darnit data root at `execution/<repository-identity>/<record_id>.json`.

- It is written mode 0600 by the remediation manifest's writer (15.6), and never inside the checkout. Mode 0600 is a POSIX permission. On Windows it sets no ACL; the record has only the ACLs it inherits from the data root.
- It holds the plan (command, host or image, repository, commit, digest), the approval and channel, the policy mode, the operator configuration digest, its state (`started`, `finished`, `failed`), the times, the exit status or timeout, and the SHA-256 digests of standard output and error.
- It holds no output content. It does hold every argument and environment value of the plan in full, as the approval prompt shows them. The digest binds them, so they are not redacted. A credential a plugin puts in `argv` or `env` is shown and stored.
- **States:**
  - A `started` record has no result, error, or outputs.
  - A `finished` record has no error.
  - A `failed` record has an error.
- **Loading.** `load_record` rejects (returns nothing for) a record whose embedded `record_id` or repository differs from the one requested, for example a file copied or renamed into place.

**Outputs.** The plugin keeps its outputs. `attach_outputs` adds references (name, location, digest) to a record whose run has ended.
- Core stores the references as given and never reads or copies the outputs.
- A reference name already recorded with another location or digest is refused.
- An attach holds `<record_id>.lock`, created exclusively beside the record, from reading to writing. A second attach meanwhile is refused and changes nothing.
- **Stale lock recovery:** a lock left by a process that died stops further attaches to that record. Once no darnit process is attaching to it, delete the lock file.

#### Scenario: Host execution in a batch
- **WHEN** a caller asks the gate to run two host plans and the person approved only the first plan's digest
- **THEN** only the first plan MUST run, and the second MUST be `needs_approval`

#### Scenario: Digest from an MCP client
- **WHEN** a caller passes the digest of a host or container plan under `prompt` with no terminal approver
- **THEN** nothing MUST run, and the outcome MUST be `needs_approval`

#### Scenario: Planted git configuration
- **WHEN** the checkout's `.git/config` sets `core.fsmonitor` or a filter driver to a command
- **THEN** preparing the run MUST NOT execute that command

#### Scenario: Partial clone with a hostile promisor remote
- **WHEN** an object is missing and the checkout's configuration enables a transport (`protocol.<name>.allow`) to a promisor remote whose upload-pack or remote helper runs a command
- **THEN** preparing the run MUST NOT execute that command, and nothing MUST run

#### Scenario: Git planted in the checkout
- **WHEN** the checkout contains a program named git, and darnit is started from the checkout or the checkout is on `PATH`
- **THEN** the gate MUST NOT run that program

#### Scenario: Plan changed after approval
- **WHEN** the caller's request, or a copy of the plan held by the approver or the runner, changes after the plan was made
- **THEN** what runs and what is recorded MUST be the approved plan, or nothing MUST run

#### Scenario: Altered object store
- **WHEN** an object in the checkout's store does not match its id
- **THEN** nothing MUST run, and the record MUST be `failed`

#### Scenario: Record cannot be written outside the checkout
- **WHEN** the darnit data root lies inside the audited checkout
- **THEN** nothing MUST run, and the outcome MUST be `error`

## Appendix C: Removed Requirements

The following requirements have been superseded: by the handler dispatch architecture, by the feature 043 remediation design (the `api_call` and `requires_confirmation` entries), by the operator configuration and trust boundary (the `.baseline.toml` entry, Section 14), by the removal of unused subsystems (the adapter, `UnifiedLocator`, and plugin protocol method entries, #487), by the removal of shared handlers, and by the removal of plugin signature verification, which never verified anything (Section 6.6).

### Removed: VerificationPassProtocol
**Reason**: Replaced by handler dispatch architecture. Pass classes that implemented this protocol (`DeterministicPass`, `PatternPass`, `LLMPass`, `ManualPass`, `ExecPass`) are superseded by handler functions registered in `SieveHandlerRegistry`.
**Migration**: Define verification logic as handler functions matching `Callable[[dict, HandlerContext], HandlerResult]` and register via `SieveHandlerRegistry.register()`. Reference handlers by name in TOML `[[passes]]` entries.

#### Scenario: Protocol no longer used
- **WHEN** a plugin needs to define custom verification logic
- **THEN** it MUST register a handler function via `SieveHandlerRegistry`
- **AND** it MUST NOT implement `VerificationPassProtocol`

### Removed: ControlSpec.passes field
**Reason**: The `passes` field stored instantiated pass class objects. All pass configuration is now stored as `HandlerInvocation` objects in `ControlSpec.metadata["handler_invocations"]`, loaded from TOML.
**Migration**: Access pass configuration via `control_spec.metadata["handler_invocations"]` instead of `control_spec.passes`.

#### Scenario: Field removed from ControlSpec
- **WHEN** code accesses a `ControlSpec` object
- **THEN** it MUST NOT reference a `.passes` attribute
- **AND** it MUST use `metadata["handler_invocations"]` for pass configuration

### Removed: ControlSpec.__post_init__ phase-order validation
**Reason**: The `__post_init__` method validated that pass objects followed the recommended phase ordering (DETERMINISTIC → PATTERN → LLM → MANUAL). With handler dispatch, execution order is determined by TOML declaration order, and no phase-order enforcement is needed.
**Migration**: Rely on TOML declaration order for pass execution sequence. No validation replacement needed.

#### Scenario: Phase ordering not enforced
- **WHEN** a control defines passes in any order
- **THEN** the framework MUST NOT emit warnings about phase ordering
- **AND** passes MUST execute in declaration order regardless of handler type

### Removed: DeterministicPass api_check and config_check callable fields
**Reason**: The `api_check` and `config_check` fields referenced Python callables (`"module:function"` strings) for deterministic verification. This pattern is replaced by custom sieve handlers registered in `SieveHandlerRegistry`.
**Migration**: Convert `api_check`/`config_check` callables to handler functions and register them via `SieveHandlerRegistry.register()`. Reference by handler name in TOML.

#### Scenario: Python callable references removed from TOML schema
- **WHEN** a control needs Python-based verification logic
- **THEN** it MUST use a custom handler referenced by name (e.g., `handler = "my_custom_check"`)
- **AND** it MUST NOT use `api_check` or `config_check` fields with `"module:function"` references

### Removed: Legacy pass class instantiation
**Reason**: The classes `DeterministicPass`, `PatternPass`, `LLMPass`, `ManualPass`, and `ExecPass` in `sieve/passes.py` are removed. All verification logic is implemented as handler functions in `builtin_handlers.py`.
**Migration**: Replace `DeterministicPass(config_check=...)` with a custom sieve handler. Replace `ManualPass(verification_steps=[...])` with a TOML `[[passes]]` entry using `handler = "manual"`. See `IMPLEMENTATION_GUIDE.md` Section 5 for the handler authoring pattern.

#### Scenario: Pass classes unavailable for import
- **WHEN** plugin code attempts to import pass classes from `darnit.sieve.passes`
- **THEN** the import MUST raise `ImportError`
- **AND** the migration path MUST be documented in `IMPLEMENTATION_GUIDE.md`

### Removed: Legacy pass re-exports from sieve package
**Reason**: The `darnit.sieve` package previously re-exported pass class constructors (`DeterministicPass`, `PatternPass`, `LLMPass`, `ManualPass`) for convenience. These re-exports have been removed from `sieve/__init__.py`. The pass dataclass definitions in `sieve/passes.py` remain available via direct import.
**Migration**: Import directly from `darnit.sieve.passes` if needed (e.g., `from darnit.sieve.passes import DeterministicPass`). However, new code SHOULD NOT construct pass instances directly — define passes in TOML instead.

### Removed: api_call remediation handler
**Reason**: Feature 043. The handler read a field (`url`) the framework configuration never set, so every declared use errored; its payloads were full-object replacements that would have removed existing platform settings. A payload cannot express "change only what is needed without weakening anything".
**Migration**: Declare a requirement with `handler = "platform_setting"` (section 4.5). A platform change with no API (organization two-factor enforcement) becomes a `manual` remediation step.

#### Scenario: api_call declared
- **WHEN** a framework TOML declares a remediation handler `api_call`
- **THEN** loading MUST fail with an error naming `platform_setting`

### Removed: requires_confirmation, dry_run_supported, and dry_run_command
**Reason**: Feature 043. They were declared but never enforced (FR-025: a safety, confirmation, or preview property is enforced or absent).
**Migration**: Use `safe = false` instead of `requires_confirmation` (section 15.3). Previews come from plan mode (section 4.2); an exec remediation declares `effects = "working_tree"` and `offline = true` instead of a `dry_run_command` (section 4.4).

### Removed: Repository-level .baseline.toml
**Reason**: The audited repository is untrusted input (Section 14). Feature 040 deprecated the file and, for one release, read only its per-control status and reason as claims and its `extends` by registered name; it is now ignored entirely (Section 14.4).
**Migration**: Run `darnit config migrate [REPO]`: claims move to `.project/darnit.yaml`, and the printed fragment goes into operator configuration after review. Select the framework with `--framework`.

#### Scenario: Repository still has .baseline.toml
- **WHEN** an audited repository contains `.baseline.toml`
- **THEN** no key in it MUST affect the audit
- **AND** the audit MUST report one notice pointing at `darnit config migrate`

### Removed: Check and remediation adapters
**Reason**: No audit or remediation path ever dispatched through them (#487). Verification runs only through the handler pipeline (Sections 3, 5) and remediation only through remediation handlers (Section 4). The adapter classes and registry (`CheckAdapter`, `RemediationAdapter`, `AdapterRegistry`, the `darnit.check_adapters` and `darnit.remediation_adapters` entry point groups), the framework TOML `[adapters]` table, the `[defaults]` keys `check_adapter` and `remediation_adapter`, and the control-level `check` key are removed.
**Migration**: Express verification as `[[controls."ID".passes]]` handler invocations; an external tool runs through `exec` (Section 3.3) or a plugin step type (Section 3.0.3). Delete `[adapters]` and `[defaults]` tables and control-level `check` keys.

#### Scenario: Control declares a check key
- **WHEN** a framework TOML control declares `check`
- **THEN** loading MUST fail as for any unknown control key (Section 2.3)

#### Scenario: Framework declares adapter tables
- **WHEN** a framework TOML has an `[adapters]` table or `[defaults]` with `check_adapter` or `remediation_adapter`
- **THEN** the framework MUST load
- **AND** no key in those tables MUST affect an audit or a remediation

### Removed: UnifiedLocator
**Reason**: `CheckContext` carried a `UnifiedLocator` that no handler read, and its uncalled `sync_to_project` was a second writer of `.project/` file references beside the remediation file-reference sync (Section 7.9). The control-level `locator` configuration and `use_locator` (Section 11) are unaffected.
**Migration**: None. Handlers read `locator.discover` through `use_locator`.

### Removed: ComplianceImplementation control, catalog, and registration methods
**Reason**: No production path called `get_all_controls()`, `get_controls_by_level()`, `get_rules_catalog()`, or `get_remediation_registry()`, and `register_controls()` was required to be a no-op (#487). Controls, SARIF rule metadata, and remediation configuration all come from the framework TOML (section 6.3). The five methods are no longer members of `ComplianceImplementation`, and the framework no longer calls `register_controls()`.
**Migration**: Delete the methods. A plugin that keeps them is still discovered; they are not called. Code that read controls from an implementation loads its framework TOML instead (`load_framework_by_name`, `load_controls_from_framework`). `FrameworkConfig.get_controls_by_level()` and `EffectiveConfig.get_controls_by_level()` are unaffected.

### Removed: Shared handlers
**Reason**: A step referencing a `[shared_handlers]` entry (`shared = "<name>"`) cached its result after its own control's `expr` was applied, so every later control referencing the same entry received that verdict and its own `expr` never ran: a false PASS. The effective configuration, which the CLI and MCP audits load, never resolved the references at all. No shipped framework used them. The `[shared_handlers]` table, the `shared` step key, and `HandlerContext.shared_cache` are removed.
**Migration**: Declare the step's full configuration on each control that needs it. Each step runs for its own control and evaluates its own `expr`.

#### Scenario: Framework declares shared handlers
- **WHEN** a framework TOML has a `[shared_handlers]` table
- **THEN** loading MUST fail with an error saying shared handlers were removed

#### Scenario: Step references a shared handler
- **WHEN** a verification or remediation step declares `shared`
- **THEN** loading MUST fail with an error saying the `shared` step key was removed, on every control-loading path

### Removed: Plugin signature verification
**Reason**: darnit never verified a plugin. Discovery always ran with `allow_unsigned = true`, so every plugin loaded. It looked each plugin up by entry point name rather than distribution name, so the lookup failed and logged a warning on every run. The verifier made no cryptographic check: it trusted a package whose self-declared author or maintainer email contained a trusted publisher name, and cached that decision for 24 hours under `~/.darnit/verification_cache`. The operator configuration keys `plugins.allow_unsigned` and `plugins.trusted_publishers`, and the framework TOML `[plugins]` table, had no reader. Removed: `darnit.core.verification` (`PluginVerifier`, `VerificationConfig`, `VerificationResult`, `VerificationCache`, `AttestationInfo`, `verify_plugin`, `DEFAULT_TRUSTED_PUBLISHERS`) and its `darnit.core` re-exports, the verification cache, the two operator configuration keys, and the framework TOML `[plugins]` models (`PluginsConfig`, `PluginConfig`, `FrameworkConfig.plugins`).
**Migration**: Delete `allow_unsigned` and `trusted_publishers` from operator configuration; operator configuration that sets them fails to load. Restrict plugins with `[plugins] allowed` (Section 6.6), and verify packages when installing them. A framework TOML `[plugins]` table can be deleted. `~/.darnit/verification_cache` can be deleted.

#### Scenario: Framework declares a plugins table
- **WHEN** a framework TOML has a `[plugins]` table
- **THEN** the framework MUST load
- **AND** no key in it MUST affect which plugins load or an audit

---

## Version History

| Version | Date | Changes |
|---------|------|---------|
| next | 2026-12-06 | Operator `[cache] ttl_seconds` configures the full-audit cache lifetime as a positive integer, defaulting to 3600 seconds; repository settings cannot override it (Sections 10.4, 14.1; #192) |
| 1.0.0-alpha.40 | 2026-12-07 | Operator `[llm] base_url` directs harness model judgments to custom or local OpenAI-compatible endpoints (Ollama, LM Studio, vLLM): preflight verifies endpoint reachability (<2s) with API keys optional, explicit provider instantiation blocks ambient environment redirection, credentials in `base_url` are rejected, and every model judgment records `llm_endpoint` (host and port) and `llm_endpoint_kind` in evidence (Section 14.1; #764) |
| 1.0.0-alpha.39 | 2026-12-06 | Remediation templates render strictly: an undefined top-level name or namespace fails the render (a `scan`, `project`, or `context` key with no value does not), and a rendered `.yml`, `.yaml`, or `.json` file must parse; either failure stops the remediation while planning (Section 4.8; #152) |
| 1.0.0-alpha.38 | 2026-12-06 | Approving a plan item whose only actions are platform change sets also approves those change sets, except high-impact ones, so `darnit run` asks once for such a step (Section 15.3; #547) |
| 1.0.0-alpha.37 | 2026-12-06 | An `exec` command or `mcp` string argument that uses `$OWNER` or `$REPO` with no value for it is ERROR, class `unavailable`, before anything runs, as `gh_api` already was (Sections 3.3, 3.8; #334) |
| 1.0.0-alpha.36 | 2026-12-06 | Baseline pending-data questions use a fresh matching full audit to omit questions whose affected controls all PASS or are N/A (Section 7.10; #649) |
| 1.0.0-alpha.35 | 2026-12-06 | `llm_eval` step settings `generated_marker`, `handwritten_prompt`, and `handwritten_analysis_hints`: selects `prompt` when an included file contains `generated_marker`, and `handwritten_prompt` otherwise, recording `llm_prompt_variant` (Section 3.5; #651) |
| 1.0.0-alpha.34 | 2026-12-04 | Branch protection remediation: review requirements use `PATCH .../required_pull_request_reviews` directly on protected branches even when reviews were not previously configured, folding into a full `PUT` only when another requirement already needs one (Section 4.5; #546) |
| 1.0.0-alpha.33 | 2026-11-28 | A `platform_setting` `require` value accepts `${context.<key>}`, expanding list values, deferring when unconfirmed, and dropping when empty (Section 4.5; #663). `get_pending_data` omits questions for keys whose affected controls are all excluded by `when` clauses under usable values (Section 7.10; #663) |
| 1.0.0-alpha.32 | 2026-11-26 | One creation per path in a remediation run: a later control planning a path another control creates reports `created_by_other_control`, in preview and apply alike (Section 15.2; `FileChange` reasons) |
| 1.0.0-alpha.31 | 2026-11-24 | `gh_api` step setting `auth_fields`: when an HTTP 2xx response omits any declared field, reports ERROR with error class `auth` naming the elevated permission requirement (Section 3.8; #753) |
| 1.0.0-alpha.30 | 2026-11-24 | An `exec` remediation step previewed in a scratch copy marks files that have uncommitted user changes in the checkout with `action = "none"` and `reason = "user_changes_present"`, reports that the command will not run, and omits files the command will not touch, matching what the apply does (Section 4.4; #543) |
| 1.0.0-alpha.29 | 2026-11-22 | `project_reference` is accepted on any step whose handler declares it in its settings, not only `file_create`; on a handler other than `file_create` it records only the file at the step's `path`. OSPS-SA-03.02 records `security.threat_model` through `project_reference` on `generate_threat_model` instead of an unconditional `project_update` (Sections 4.3, 7.9; #545) |
| 1.0.0-alpha.28 | 2026-11-22 | Fenced JSON block returned by `remediate_audit_findings` omits file contents in `file_changes` in the plan and outcomes (keeping `path`, `action`, `reason`, `ignored`, `before_digest`, and `after_digest`) to keep report output within client limits (Section 15.4; #725) |
| 1.0.0-alpha.27 | 2026-11-20 | Operator `[llm] provider = "openai"` selects OpenAI for the harness's model judgments: `model` is required for it, the key is read from `OPENAI_API_KEY`, the credential check runs after `[llm]` is applied, and every model judgment result records the model as `<provider>:<model>` in `llm_model` (Section 14.1; #764) |
| 1.0.0-alpha.26 | 2026-11-20 | Preflight context check and tool guard allow ready remediations to proceed: ready controls preview and apply with platform requests planned for them, while controls requiring unconfirmed context report `needs_confirmation`; the run blocks only when every failing control lacks context (Sections 7.10, 15.4; #767) |
| 1.0.0-alpha.25 | 2026-11-19 | OpenSSF Security Insights (schema 1.x and 2.x) proposes `security_contact` as a sieve-hint candidate with the file's repository-relative path as its origin; it never writes the loaded configuration, never replaces a stored value, and its policy link is not imported (Section 7.12; #497) |
| 1.0.0-alpha.24 | 2026-11-17 | Composite framework loading fails when `include_controls` lists an ID absent from its source (Section 2.1; feature 013; #723) |
| 1.0.0-alpha.23 | 2026-11-17 | `exec` omits `GH_TOKEN` and `GITHUB_TOKEN` from the child environment when the value is exactly `""` (Sections 3.3, 4.4; #752). An undeclared CLI argument rejection is ERROR, class `usage`; other undeclared exits stay INCONCLUSIVE with `unexpected_exit`; a code in `pass_exit_codes` or `fail_exit_codes` stays PASS or FAIL with no class (Sections 3.3, 5.2; #752) |
| 1.0.0-alpha.22 | 2026-10-25 | Plugin signature verification removed: it made no cryptographic check and never refused a plugin; `[plugins] allowed` is applied before a plugin left out is loaded; operator `plugins.allow_unsigned` and `plugins.trusted_publishers` fail loading; the framework TOML `[plugins]` table is not read (Sections 6.5, 6.6, 14.1; Appendix C) |
| 1.0.0-alpha.21 | 2026-10-29 | Removed shared handlers (`[shared_handlers]`, the `shared` step key): a second control referencing a shared step got the first control's verdict without evaluating its own `expr`, and the effective configuration never resolved them; declaring either now fails loading (Section 3.0.3; Appendix C) |
| 1.0.0-alpha.20 | 2026-10-29 | Framework selection: MCP, agent and harness state, and tool arguments name a registered framework only, never a path; a framework file given by path is refused inside the audited repository (Sections 10.5, 14.5) |
| 1.0.0-alpha.19 | 2026-10-23 | `generate_threat_model` registers plan support: its files record the UTC scan date, not a time, so the preview equals the apply. Changed outcomes also list files kept because of uncommitted user changes (Sections 4.2, 12, 15.4; #673) |
| 1.0.0-alpha.18 | 2026-10-23 | `generate_threat_model` writes only through the remediation executor and the run manifest: the remediation handler returns `FileChange`s and has ceiling `{}`, and the MCP tool writes only to a validated repository path (Sections 3.0.1, 4.2, 12, 15.8) |
| 1.0.0-alpha.17 | 2026-10-18 | Reads of the audited repository resolve symbolic links and stay inside it: a path that resolves outside is never read, never counts as present, and is recorded in `skipped_outside_repository`; CEL `file_exists` follows the same rule (Sections 3.0.4, 3.5, 3.7) |
| 1.0.0-alpha.16 | 2026-10-08 | `ComplianceImplementation` reduced to its five used members; `get_all_controls`, `get_controls_by_level`, `get_rules_catalog`, `get_remediation_registry`, and `register_controls` removed (Section 6.3; Appendix C; #487). `register_handlers()` is the handler registration hook, `register_sieve_handlers()` accepted only for compatibility, import-time registration not introspectable (Sections 6.4, 12; #451) |
| 1.0.0-alpha.15 | 2026-10-08 | Removed the never-dispatched adapter system (`[adapters]`, `[defaults]` adapter keys, control-level `check`, `AdapterRegistry`) and `UnifiedLocator` with its `sync_to_project` writer (Sections 2.1, 6.5, 7.9; Appendix C; #487) |
| 1.0.0-alpha.14 | 2026-10-07 | `repro_witness_attestation`: Witness/in-toto runtime-trace verification moves out of `repro_hermetic_build` into its own step type with ceiling `{fail}`, bound to the audited commit and reading only the runtime-trace predicate; a verified clean trace is evidence, not PASS (Sections 3.0.1, 12; #553) |
| 1.0.0-alpha.13 | 2026-10-06 | Error class `unexpected_exit`: an `exec` step whose undeclared exit code has no identified cause no longer reports `network`; exit code 127 reports `missing_tool` (Sections 3.3, 5.2; #562) |
| 1.0.0-alpha.12 | 2026-10-04 | Repository-level `.baseline.toml` is no longer read: one notice points at `darnit config migrate`, framework selection only by `--framework` or a tool argument (Sections 2.3, 10.5, 14.4, 15.1; Appendix C) |
| 1.0.0-alpha.11 | 2026-10-04 | Close remaining false-PASS paths (feature 044): an expression that cannot be evaluated or is not boolean makes the step ERROR, expression names per step type with usable `project` values and a repository-aware `file_exists`, load-time expression reference check (Section 3.7); step registration declares `settings` and `expression_names`, plugins cannot replace a registered step type, and unknown control keys, unknown step keys, and unregistered step types fail loading (Sections 2.3, 3.0.3); reproducibility step types conclude only FAIL (Sections 3.0.1, 12); `expr_decides`, an expression that decides on a handler PASS (Sections 3.0.3, 3.7); `gh_api` `evidence_fields`, required for personal records (Section 3.8); `file_must_exist` replaced by the registered `file_exists` (Section 3.2); field tables corrected to what each handler reads (Sections 3.3-3.5) |
| 1.0.0-alpha.10 | 2026-10-02 | Remediation safety (feature 043): plan/apply protocol and single writer (Section 4.2), `platform_setting` (4.5), exec `effects`/`offline` and no platform state from exec (4.4), `file_create.project_reference` (4.3), remediation policy, digest-bound approval, outcomes, re-check, run manifest, and version-control rules (Section 15); removed `api_call`, `requires_confirmation`, `dry_run_supported`, `dry_run_command` (Appendix C) |
| 1.0.0-alpha.9 | 2026-09-29 | Context value standing, confirmation records, lapse, detection fallbacks, canonical keys, reads never write, targeted project-file writes, confirmation tool contract (Sections 7.4-7.11, feature 042) |
| 1.0.0-alpha.8 | 2026-02-16 | Added audit result cache (Section 10.4): audit writes cache, remediate reads cache, post-remediation invalidation |
| 1.0.0-alpha.7 | 2026-02-13 | Migrated to handler dispatch architecture: pass classes replaced by named handlers, passes use TOML array-of-tables syntax, register_controls() becomes no-op, removed legacy pass classes (Appendix C) |
| 1.0.0-alpha.5 | 2026-02-08 | Added locator integration (Section 11), handler registry (Section 12) |
| 1.0.0-alpha.4 | 2026-02-07 | Added framework purity requirements (Section 10.5), report parameterization |
| 1.0.0-alpha.3 | 2026-02-06 | Added audit pipeline requirements (Section 10) |
| 1.0.0-alpha.2 | 2026-02-05 | Added CEL expressions, handler registration, Sigstore verification |
| 1.0.0-alpha | 2026-02-04 | Initial authoritative specification |
