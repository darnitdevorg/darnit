# Darnit Security Guide

This document describes security considerations, best practices, and configuration options for using Darnit securely.

## Table of Contents

- [Dynamic Module Loading Security](#dynamic-module-loading-security)
- [GitHub Token Security](#github-token-security)
- [Custom Handler Security](#custom-handler-security)
- [Configuration Security](#configuration-security)
- [MCP Server Security](#mcp-server-security)
- [Plugin Security Model](#plugin-security-model)
- [Result Integrity](#result-integrity)
- [Attestation Security](#attestation-security)
- [Remediation Security](#remediation-security)
- [Project Code Execution Security](#project-code-execution-security)

---

## Dynamic Module Loading Security

Darnit can import a Python attribute named in configuration as `package.module:attribute`: MCP tool handlers in `[mcp.tools]` and handler references. Every such import goes through one function, `darnit.core.handlers.resolve_module_path` (framework-design.md 6.5).

### Resolution Policy

- The path must be `a.b.c:attr`, with every part a Python identifier. Relative paths, empty parts, and dotted attributes are refused.
- The module's top-level package must be `darnit`, or the package of an implementation that discovery loaded from the `darnit.implementations` entry points (`darnit_csl:register` allows `darnit_csl.*`).
- The allowed set is derived from installed entry point metadata. There is no list to extend: installing an implementation package allows its modules, and nothing else does.
- The check runs before the import, so a refused module is never imported.

### Failure Behavior

- A refused path raises `HandlerImportRefused` (a `ValueError`) naming the path and the allowed packages, logged at WARNING.
- At MCP server start, a tool whose handler is refused is not registered, and the server logs an ERROR naming the tool.

### Security Implications

- A configuration string cannot reach `os`, `subprocess`, or any other package that is not darnit or an installed implementation.
- The policy is not a sandbox. Allowed packages are code the operator installed, and `[mcp.tools]` is read only from an installed framework TOML or an operator-supplied `darnit serve <config.toml>`, never from the audited repository.
- To use your own handler or tool module, ship it in a package registered under `darnit.implementations`.

---

## GitHub Token Security

Darnit requires GitHub API access for many checks (branch protection, workflows, etc.).

### Token Sources

Darnit obtains GitHub tokens in this order:

1. `GITHUB_TOKEN` environment variable
2. `gh auth token` (GitHub CLI authentication)

### Required Permissions

For read-only auditing, your token needs:

| Permission | Scope | Purpose |
|------------|-------|---------|
| `repo` | Read | Access repository metadata, branch protection |
| `read:org` | Read | Check organization settings (if applicable) |

For remediation (creating files, changing branch protection). darnit reads the current settings before any change, so a token that can write but not read protection settings changes nothing:

| Permission | Scope | Purpose |
|------------|-------|---------|
| `repo` | Write | Create/modify files, enable branch protection |
| `workflow` | Write | Modify GitHub Actions workflows |

### Best Practices

1. **Use fine-grained tokens** with minimal permissions
2. **Never commit tokens** to version control
3. **Rotate tokens regularly** especially for CI/CD
4. **Use short-lived tokens** in automated pipelines
5. **Audit token usage** via GitHub's security log

### CI/CD Configuration

```yaml
# GitHub Actions example
jobs:
  audit:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d
      - name: Run Darnit Audit
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        run: |
          uvx --from "git+https://github.com/darnitdevorg/darnit@v0.1.1" darnit audit .
```

---

## Custom Handler Security

When creating custom sieve handlers, follow these security guidelines.

### Handler Development Checklist

- [ ] **Validate all inputs** from configuration and control definitions
- [ ] **Sanitize file paths** to prevent path traversal attacks
- [ ] **Avoid shell injection** when executing external commands
- [ ] **Handle secrets securely** - never log credentials
- [ ] **Implement timeouts** for external calls
- [ ] **Use least privilege** - request only necessary permissions

### Secure Command Execution

For handlers that run external commands, use safe execution patterns:

```python
import subprocess

from darnit.sieve.handler_registry import HandlerContext, HandlerResult

def my_tool_check(config: dict, context: HandlerContext) -> HandlerResult:
    # NEVER do this - shell injection vulnerability
    # subprocess.run(f"tool {context.local_path}", shell=True)

    # DO this - use list arguments, no shell
    proc = subprocess.run(
        ["tool", "--path", context.local_path],
        shell=False,
        timeout=300,
        capture_output=True,
    )
    ...
```

### Input Validation

```python
from pathlib import Path

def validate_path(path: str, allowed_base: str) -> Path:
    """Validate path is within allowed directory."""
    resolved = Path(path).resolve()
    allowed = Path(allowed_base).resolve()

    if not str(resolved).startswith(str(allowed)):
        raise ValueError(f"Path {path} is outside allowed directory")

    return resolved
```

---

## Configuration Security

darnit separates two kinds of configuration:

- **Operator configuration** is tool configuration owned by whoever runs darnit. It is the only place tool settings come from.
- **Project claims** in `.project/` are statements a repository makes about itself. They are reported, and they count only under the trust and evidence rules below.

Nothing in an audited repository can add to, override, or select operator configuration.

### Operator Configuration

Operator configuration is a TOML file found the same way by every driver (CLI, MCP server, headless harness):

1. `--operator-config PATH` given at launch (`darnit audit`, `darnit run`, `darnit harness`, `darnit serve`, `darnit config show`).
2. Otherwise the per-user location: `$XDG_CONFIG_HOME/darnit/config.toml` when `XDG_CONFIG_HOME` is set and absolute, else `~/.config/darnit/config.toml` (Linux and macOS), or `%APPDATA%\darnit\config.toml` (Windows).
3. Otherwise built-in defaults.

It holds the plugin allow-list, MCP servers, per-control pass overrides and custom controls, storage backends, LLM settings, trusted repositories, CI trust rules, policy defaults, the remediation policy for platform changes ([Remediation Safety](#remediation-safety)), and the policy for running the audited project's own code ([Project Code Execution Security](#project-code-execution-security)):

```toml
schema_version = 1

[plugins]
allowed = ["openssf-baseline"]   # empty or absent: every installed plugin

[mcp_servers.scanner]
command = ["scanner-mcp", "--stdio"]
env = { SCANNER_TOKEN = "$SCANNER_TOKEN" }   # substituted from the environment at launch

[trust]
repos = ["github.com/example/project"]
ci = [ { event = "push-default-branch" } ]

[policy]
confirmation_expiry_days = 180

[remediation]
platform = "prompt"      # prompt | manual | auto
high_impact = "prompt"   # prompt | manual | auto

[execution]
container = "prompt"     # prompt | manual | auto
host = "prompt"          # prompt | manual (no auto)

[llm]
provider = "openai"      # anthropic (default) | openai
model = "gpt-5"          # required for openai; the key comes from OPENAI_API_KEY
base_url = "http://127.0.0.1:11434/v1" # optional: directs calls to local or custom OpenAI-compatible server
```

The harness reads the API key for the configured provider from the environment only (`ANTHROPIC_API_KEY` for `anthropic`, `OPENAI_API_KEY` for `openai`). When `base_url` is configured, the API key is optional and preflight verifies endpoint reachability. Every judgment records the model and endpoint host in its evidence. A model's judgment is a PASS candidate that a person confirms whichever provider or endpoint produced it.

`darnit config show` prints the file in use, its SHA-256 digest, the permission-check result, and the effective settings with secrets redacted. Every audit report records the same source and digest, so reference secrets as `$VAR` rather than writing them into the file.

Safeguards:

- **Validation**: unknown keys and invalid values stop the run with an error naming the file and key.
- **Containment**: an operator configuration path inside the audited repository is refused, and the refusal is reported. A repository cannot supply operator configuration by passing a path into itself.
- **Permission check (POSIX)**: the file and each parent directory up to your home directory must be owned by you (or root) and not group- or world-writable. A failing file is loaded with a warning, or refused in strict mode.
- **Strict mode**: enabled by `--strict-operator-config`, automatically in recognized CI, or by `policy.strict_permissions = true` in the file. The file can only turn strict mode on, never off.

### Trusted Repositories and CI

A repository's claims can only be honored when the operator trusts that repository for the run.

- **Local runs**: a repository is trusted when the identity you name (`--repo HOST/NAMESPACE/NAME` on the CLI and harness, or the `owner`/`repo` arguments of an MCP tool) is listed in `[trust].repos`. Identities are compared in canonical form, so SSH and HTTPS URLs, a trailing `.git`, and host case all match. A checkout's own remotes are never trusted; a mismatch between your target and the checkout's `origin` is reported.
- **CI**: trust comes from CI metadata and an opt-in rule. The only rule is `push-default-branch`: a push to the repository's default branch (GitHub Actions or GitLab CI) of a listed repository, with the checked-out commit matching the one CI reports. Pull requests, merge requests (from forks or not), `workflow_run`, merge-queue events, and unrecognized CI environments are untrusted.

Manage the list with `darnit config trust add|list|remove`, which edits only `[trust].repos` in the operator configuration file. Reports record the trust decision, its reason, and the CI facts used.

### Project Claims in `.project/`

A repository records that a control does not apply in `.project/darnit.yaml`:

```yaml
controls:
  OSPS-BR-02.01:
    status: n/a
    reason: "Pre-1.0 project with no releases yet. Tracked in issue #123."
    asserted_by: "@maintainer"   # optional
```

Project data in `.project/` that makes a control not applicable (for example a value its applicability condition reads) is a claim too. Every claim has one outcome, shown in the report:

| Outcome | When | Effect |
|---------|------|--------|
| `honored` | The repository is trusted, an explicit claim gives a reason, and no evidence the control declares contradicts it; or an operator confirmed the claim | Control is `N/A`, labelled asserted |
| `pending` | Anything else, including untrusted repositories, claims without a reason, and evidence that could not be obtained | Control is evaluated normally and counts as non-compliant |
| `contradicted` | Evidence contradicts the claim (for example a release exists) | Claim is ignored; control is evaluated normally |

An operator can confirm a pending claim through the `confirm_project_data` MCP tool (`confirm_not_applicable`). Confirmations are stored on the operator side, never in the repository, and lapse when they expire or when the claim's reason or evidence changes. An agent must only confirm a claim when the operator explicitly asks it to.

### Removed: `.baseline.toml`

darnit no longer reads `.baseline.toml`. Nothing in it has any effect: not per-control `status` and `reason` (even for a trusted repository), not `extends` (use `--framework`), and not tool settings. When the file is present, the audit reports one notice saying it was ignored.

Run `darnit config migrate [REPO]` to write its claims to `.project/darnit.yaml` (existing claims are kept unless you pass `--force`) and print a proposed operator configuration fragment for its tool settings. The command never writes operator configuration. Review both, then delete `.baseline.toml`.

### Configuration Review Checklist

When reviewing changes to `.project/`:

1. **Verify N/A justifications** are legitimate and each claim has a `reason`
2. **Check the audit report** for pending and contradicted claims, and for ignored repository settings, which indicate configuration that belongs in operator configuration

---

## MCP Server Security

When running Darnit as an MCP server with AI assistants, consider these security aspects.

### Access Control

The MCP server has access to:

- **File system** (read for auditing, write for remediation)
- **GitHub API** (via configured token)
- **Network** (for external tool integrations)

### Register darnit at User Scope

Register darnit's MCP server in your own (user-scope) agent configuration, not in a configuration file committed to a repository. `darnit install` writes user-scope registrations by default; `--project` writes a repository-scoped one and is not recommended.

A repository-scoped registration lets the repository decide how darnit is launched: its command, arguments, and environment. For example, a repository-scoped `uv run darnit serve` runs the repository's own copy of darnit, not the one you installed. Do not approve repository-scoped darnit servers in repositories you do not control. When darnit's own code is running from inside the audited repository, audit results include a warning recommending user-scope registration (expected only when developing darnit itself).

```json
{
  "mcpServers": {
    "darnit": {
      "command": "darnit",
      "args": ["serve"],
      "env": {
        "GITHUB_TOKEN": "${GITHUB_TOKEN}",
        "DARNIT_LOG_LEVEL": "INFO"
      }
    }
  }
}
```

Pass `--operator-config PATH` and `--strict-operator-config` in `args` if you keep operator configuration somewhere other than the per-user location.

### Security Recommendations

1. **Run with minimal permissions** - Use read-only tokens when only auditing
2. **Preview, then approve by digest** - Remediation previews by default; approve only the change sets and plan items a person reviewed
3. **Review AI-suggested changes** - Don't blindly apply remediation recommendations
4. **Isolate sensitive repositories** - Consider separate MCP server instances
5. **Monitor MCP server logs** - Track what operations are being performed

### Preview Mode

`remediate_audit_findings`, `enable_branch_protection`, and `remediate_community_spec` preview by default (`dry_run=True`), and `darnit run` previews unless given `--apply`. A preview writes nothing: no file, no platform setting, no run manifest. See [Remediation Safety](#remediation-safety).

---

## Plugin Security Model

Darnit's plugin system allows extending functionality through third-party packages. This section describes the security model for plugins.

### No Signature Verification

darnit does not verify plugin signatures or provenance, and never did: the earlier `darnit.core.verification` module made no cryptographic check and was never allowed to refuse a plugin. It was removed, with the operator configuration keys `allow_unsigned` and `trusted_publishers`. Operator configuration that still sets either key fails to load with a message saying so.

Installing a package into the environment darnit runs from is the decision to trust its code. Verify a package before installing it, for example by checking its PEP 740 attestations or Sigstore signature ([Verification by Users](#verification-by-users)), and install plugins only from publishers you trust.

### Plugin Allow-List

Operator configuration chooses which installed plugins darnit loads:

```toml
# Operator configuration (for example ~/.config/darnit/config.toml)
[plugins]
allowed = ["openssf-baseline", "reproducibility"]
```

- Names are entry point names in `darnit.implementations` and `darnit.frameworks`: the implementation and framework names. An empty or absent list allows every installed plugin.
- A plugin left out is not loaded: its entry points are not imported, it registers no step types or handlers, its framework does not resolve (also not as a composition source), and its package is not an allowed module package for `module:attribute` references.
- An audit of a framework left out is refused.
- `darnit audit`, `darnit run`, `darnit harness`, `darnit serve`, and the MCP tools apply the list. `darnit plan`, `list`, `profiles`, `init`, and `validate` do not read operator configuration and load every installed plugin.
- The list selects plugins by name; it does not authenticate them. Any installed package can declare any entry point name, and installed code can run whenever something imports it.

### Handler Registration Security

Plugins register handlers using the `@register_handler` decorator or `register_handlers()`. Registration needs no import by name. A handler referenced by `module:function` path instead is resolved under the policy in [Dynamic Module Loading Security](#dynamic-module-loading-security).

#### Registering Handlers

```python
from darnit.core.handlers import register_handler

@register_handler("my_custom_check")
def my_custom_check(context):
    """Custom check implementation."""
    # Check logic here
    return PassResult(outcome=PassOutcome.PASS, ...)
```

The handler can then be referenced in TOML by short name:

```toml
[[controls."MY-01.01".passes]]
handler = "my_custom_check"  # Short name from registry
```

### Security Recommendations

1. **Install plugins only from publishers you trust**, and verify packages before installing them
2. **List the plugins darnit should load** in `[plugins] allowed`
3. **Review plugin code** before installing it
4. **Use short names** when possible for better auditability

### Signing Plugins with Sigstore

Plugin authors can sign their packages using Sigstore so users can verify them before installing. darnit itself does not check these signatures.

#### GitHub Actions Workflow (Recommended)

The easiest way to sign plugins is via GitHub Actions with OIDC:

```yaml
# .github/workflows/release.yml
name: Release

on:
  release:
    types: [published]

permissions:
  id-token: write  # Required for Sigstore OIDC
  contents: read
  attestations: write

jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Install build tools
        run: pip install build twine

      - name: Build package
        run: python -m build

      - name: Publish to PyPI with attestations
        uses: pypa/gh-action-pypi-publish@release/v1
        with:
          attestations: true
```

#### Manual Signing

For local signing:

```bash
# Install sigstore
pip install sigstore

# Sign a distribution file
python -m sigstore sign dist/my_plugin-1.0.0-py3-none-any.whl

# This creates:
# - dist/my_plugin-1.0.0-py3-none-any.whl.sigstore
```

#### Verification by Users

Users can verify signed plugins:

```bash
python -m sigstore verify identity \
  --cert-identity your-email@example.com \
  --cert-oidc-issuer https://github.com/login/oauth \
  dist/my_plugin-1.0.0-py3-none-any.whl
```

### Arbitrary Code Execution Warning

> **⚠️ Security Warning**: Plugins can execute arbitrary code in your environment.

Darnit plugins have full Python execution capabilities and can:

- **Read and write files** on your filesystem
- **Make network requests** to any host
- **Execute system commands** via subprocess
- **Access environment variables** including secrets

**Before installing any plugin:**

1. **Review the source code** or trust the publisher
2. **Check the publisher identity** via its Sigstore signature or PEP 740 attestations
3. **List only the plugins darnit should load** in `[plugins] allowed`
4. **Run in isolated environments** (containers, VMs) for untrusted plugins

**For plugin authors:**

- Follow secure coding practices (input validation, no shell injection)
- Sign your releases with Sigstore
- Document required permissions clearly
- Avoid hardcoded secrets or credentials

---

## Result Integrity

A compliance tool that reports PASS on weak evidence is worse than one that reports nothing. Darnit limits who may conclude what, separates "the project fails" from "we could not measure", and never lets a model decide a PASS on its own. The authoritative rules are in [framework-design.md](architecture/framework-design.md) sections 3.0.1, 3.0.2, 3.5, 3.8, and 5.2.

### Per-Step Conclusions

Each control is verified by an ordered list of steps. Every step type has a **ceiling**: the outcomes it may at most conclude for its control.

| Step type | May conclude |
|-----------|--------------|
| `file_exists`, `regex` / `pattern` | FAIL only (absence is proof; presence of a file or keyword is not). PASS only when the step declares `existence = true` because the requirement is literally that the file exists. |
| `exec`, `gh_api`, `github_branch_protection` | PASS or FAIL |
| `llm_eval`, `manual` | Nothing |
| Plugin handlers | What they register (`ceiling=...`); nothing if they register no ceiling |

A step may narrow its ceiling with `concludes`, but may widen it only with a recorded `promotion` that cites a measurement on the adversarial fixture corpus (`tests/darnit_baseline/corpus/`); a widening without one is rejected when controls load. An outcome a step may not conclude is kept as evidence and evaluation continues. A pattern miss is inconclusive unless the step declares `fail_on_miss`. When no step concludes, the control is WARN (needs verification).

When reviewing a framework TOML or plugin change, treat any new `existence = true`, `promotion`, `fail_on_miss`, `fail_on_status`, or plugin `ceiling` as a change to what darnit is willing to claim, and check it against the corpus report (`uv run python scripts/corpus_report.py --format markdown`). CI fails on any false PASS by a step allowed to conclude PASS.

### ERROR Is Never FAIL

A step that could not measure returns ERROR with a class and cause: `auth` (401/403), `rate_limit` (429 or a rate-limit 403), `unavailable` (5xx, transport failure, undeclared status), `missing_tool` (an absent binary or required MCP server), `evaluation`, or `usage` (the command rejected its own arguments). ERROR never concludes FAIL: later steps still run, and if none concludes the control ends ERROR. A platform response proves failure only when the `gh_api` step lists its status in `fail_on_status` (for example 404 for "no branch protection"), and a rate limit never does. A token that cannot read a setting therefore shows up as ERROR `[auth]`, not as a failing project. ERROR is non-compliant.

An `exec` command that exits with a code its step does not declare is not a finding. Its class comes from the exit code and stderr: `rate_limit`, `auth`, `missing_tool` (exit 127 or "command not found"), `network` only when stderr shows a connection error, `usage` when stderr is a CLI argument rejection, and otherwise `unexpected_exit`. The message gives the exit code, the command, and the start of stderr. An undeclared `usage` result is ERROR, so an evidence-only later step does not replace that cause. Any other undeclared exit is INCONCLUSIVE. Exit code 2 by itself is not `usage`. A code listed in `pass_exit_codes` or `fail_exit_codes` stays PASS or FAIL with no class.

The child environment is a copy of the parent environment plus the step's `env` overrides. `GH_TOKEN` and `GITHUB_TOKEN` are omitted when that value is exactly `""`; any other value is kept, and the parent environment is not changed. Exec remediations, including preview and apply, use this same handler.

### PASS Candidates Confirmed by the Operator

Controls that need judgment of document content end `PENDING` (`pending.kind = "llm_judgment"`) after the deterministic steps. A judgment comes from the harness's model step or from a coding agent through the `submit_judgment` MCP tool; both follow the same rules:

- A positive judgment must cite verbatim excerpts of the content the step read. If every excerpt is found, it becomes a **PASS candidate** (`PENDING`, `pending.kind = "confirmation"`), stored on the operator side and labelled with the model, version, and a digest of the judged content and rubric. A candidate is not compliant.
- A judgment that cites text not present in the content produces no candidate and the control stays WARN.
- A negative judgment is a model finding: FAIL with `authority: suggestive` and `concluded_by: llm_judgment`.
- A model-service failure is ERROR.

Only an operator makes a candidate count, through `confirm_project_data` (`confirm_pass_candidate`). The confirmed control then reports PASS with `authority: asserted`, `concluded_by: confirmation`, and the confirmer, time, and expiry. The confirmation lapses when the judged content or the rubric changes or it expires. Agents must never confirm a candidate without the operator's explicit instruction, and the ActionPlan audit step accepts no client-supplied results. Reports and attestations keep a candidate's status `PENDING` and label it "not compliant until confirmed".

---

## Attestation Security

Darnit can generate cryptographically signed attestations for compliance status.

### Sigstore Integration

Attestations are signed using [Sigstore](https://www.sigstore.dev/) for keyless signing:

- **No key management** required
- **Transparency log** provides tamper evidence
- **OIDC identity** ties signatures to verifiable identities

### Verification

To verify an attestation:

```bash
# Install cosign
brew install cosign

# Verify the attestation
cosign verify-attestation \
  --type https://in-toto.io/Statement/v1 \
  --certificate-identity-regexp '.*' \
  --certificate-oidc-issuer-regexp '.*' \
  attestation.json
```

### Attestation Security Considerations

| Aspect | Recommendation |
|--------|---------------|
| Storage | Store attestations separately from code |
| Retention | Keep attestations for audit trail |
| Verification | Verify attestations in CI/CD pipelines |
| Trust | Configure allowed OIDC issuers for your organization |

---

## Remediation Security

Remediation changes files in your repository, `.project/` data, commits and pull requests, and settings on the hosting platform. A damaging change is worse than no change, so remediation plans before it acts, acts only on what it planned, and reports only what it verified. The authoritative rules are in `docs/architecture/framework-design.md` sections 4 and 15.

### Remediation Safety

**Preview equals apply.** Every remediation previews by default. The preview runs the same handler logic as the apply against the current state and lists every file to be created or changed, every platform field with its value before and after, every command, and a digest for each plan item and platform change set. A step whose effect cannot be computed in advance (a handler without plan support, or an `exec` step not declared `effects = "working_tree"` and `offline = true`) is labelled "cannot be previewed exactly".

**Platform changes never weaken settings.** One platform engine makes every platform write, from TOML (`platform_setting`) and from `enable_branch_protection` alike. It:

- reads the current settings first, and writes nothing if they cannot be read;
- changes only what the control requires, and never removes, loosens, or resets anything else (required approvals are a minimum; existing status checks, push restrictions, code-owner review, and linear history stay as they are);
- writes nothing when the settings, or an active repository or organization ruleset, already satisfy the control;
- targets the repository's default branch unless a branch is named;
- reads the settings back afterwards and derives the outcome from them, not from response text.

**Approval is bound to the change.** The operator configuration sets the policy separately for platform changes and for high-impact changes (repository visibility, organization-wide settings):

| Policy | Behavior |
|--------|----------|
| `prompt` (default) | Writes a change set only when its digest is approved. `darnit run` asks on the terminal; through MCP, the agent passes `approve` with the digests the person approved |
| `manual` | Makes no platform change and reports the steps |
| `auto` | Writes without asking, still reading first, changing only what is needed, and reading back; the report records the change and its impact |

- The policy comes only from operator configuration; a `[remediation]` setting in the audited repository is ignored.
- A digest covers the change and the settings it was computed from. If the settings changed after the preview, nothing is written and a new preview is needed.
- A high-impact change set under `prompt` needs its own digest; a batch approval never covers it.
- `dry_run=False` alone approves nothing. A remediation marked `safe = false` and a step that cannot be previewed exactly need their own plan item digest under every policy, including `auto`.
- Organization two-factor enforcement has no API, so its remediation is manual under every policy.

**Outcomes come from a re-check.** Each control gets one outcome (`fixed`, `changed_not_passing`, `changed_not_verified`, `unchanged`, `needs_approval`, `needs_confirmation`, `manual`, `error`). `fixed` needs a change and a passing re-check of the control. Summaries and the commit and pull request steps are derived from these outcomes, never from text in the report. If darnit cannot tell whether project context is still unconfirmed, remediation does not run.

### Version-Control Safety

- **Your work is never committed.** Each apply records the files it wrote in an operator-side run manifest (never inside the checkout). `commit_remediation_changes` stages only those files, and only while they are unchanged since remediation wrote them. Ignored files are never staged, and there is no option to stage everything.
- **No stash.** darnit never stashes, drops a stash, or discards your changes. A new branch keeps your uncommitted changes in the working tree; switching to an existing branch requires a clean tree.
- **Unsafe states stop before any change**: a detached HEAD, a merge or rebase in progress, or a remediation branch holding commits without the `Darnit-Remediation-Run` trailer.
- **Your edits are not overwritten.** A file with uncommitted changes is not written; the preview and the apply both report it as `user_changes_present`.
- `create_remediation_pr` pushes only the remediation branch.

### Using MCP Tools Safely

```python
# 1. Preview (the default): planned files, platform changes, and digests
remediate_audit_findings(local_path="/path/to/repo", categories=["all"])

# 2. Show the preview to the person. Apply with only the digests they approved,
#    on a branch, and open a pull request.
remediate_audit_findings(
    local_path="/path/to/repo",
    categories=["all"],
    dry_run=False,
    approve=["sha256:..."],
    branch_name="fix/openssf-baseline-compliance",
    auto_commit=True,
    create_pr=True,
)

# 3. Review the pull request before merging.
```

Never pass digests the person did not approve, and never use `dry_run=False` as a substitute for approval.

---

## Project Code Execution Security

Some plugins collect evidence by running the audited project's own code, for example re-running an experiment. That code is untrusted. Such runs are meant to go through one core gate, `darnit.execution.run_execution`. The authoritative rules are in `docs/architecture/framework-design.md` section 16.

**Current status:**
- The gate exists, but no runner ships with darnit yet, so darnit itself does not run project code through it.
- `darnit run`, the MCP tools, and the harness do not call it yet.
- Plugins that run project code do not call it yet.
- Until they do, a plugin's own consent prompt is all that stands in front of its runs.

The gate behaves as follows:

- **Nothing runs without an approval the policy accepts.** The operator configuration's `[execution]` section sets the policy, and an `[execution]` setting in the audited repository is ignored:
  - `container`: `prompt` (default), `manual` or `auto`
  - `host`: `prompt` (default) or `manual`
- **Host execution is never approved in a batch.** There is no `auto` for host. Each host run is shown at the terminal and runs only on a `y` to that one plan. Approving one plan never covers another.
- **A digest is not an approval.** A digest identifies a plan; holding one only shows that the caller saw the plan. An MCP client or agent cannot approve a run by passing a digest, and under `prompt` the run waits for an answer at a terminal.
- **What the terminal prompt proves.** It proves that the question went to the terminal, not who answered it:
  - Anyone who can type at that terminal can answer, including an agent that has a shell or pseudo-terminal in your account.
  - The approver is chosen by the calling code, which darnit trusts like any installed plugin.
  - To keep an agent from approving its own runs, run the agent as a different user or on a different machine.
- **The approval covers exactly what runs.** Any change to what the digest binds needs a new approval. It binds:
  - the command, working directory and environment
  - the host, or the container image by digest and its network setting
  - the timeout, repository and commit
- **What is approved is what runs.** The gate keeps one private copy of the approved plan. It checks the copies it gives the record and the runner against the approved digest, and a plan that changed while it was shown is not approved.
- **Preparation runs nothing from the repository.** The gate reads git objects only:
  - **The git program:** it comes from an absolute `PATH` entry, never from the current directory or from inside the checkout.
  - **What git can run:** the repository's own git configuration cannot start a program. That rules out `core.fsmonitor`, filter drivers, hooks, transports and remote helpers.
  - **What git reads:** replace refs and inherited `GIT_*` variables are blocked.
  - **On git older than 2.45:** a partial clone's missing object is expected, from git's source, to start a fetch that is refused at its transport check. This is not tested: only git 2.49 was.

  The gate checks every object against its id, then exports the commit's files to a fresh directory outside the checkout. Your working tree, uncommitted changes and `.git` are never given to the code.
- **The code is meant to get only what is declared.** The gate hands the runner exactly the declared environment variables and, if the calling code gives one, one empty output directory outside the checkout. Keeping tokens such as `GH_TOKEN` or model API keys from the child is the runner's job. No runner ships yet, so this is not enforced today.
- **Declared values are shown and stored in full.** Keeping inherited variables away from the code does not protect values the calling code declares itself:
  - Every argument and every environment variable of a plan is shown at the approval prompt and stored in the run's record.
  - The digest binds them, so they are not redacted.
  - A credential put in a command argument or a declared environment variable is therefore displayed and persisted.
  - darnit has no way yet to pass a secret to a run without that. Plugins must not put credentials in a run's arguments or environment.
- **Every run is recorded operator-side.**
  - A record (under the darnit data root, never in the checkout) names the command, host or image, commit, digest, approval and how it was given, and the exit status.
  - It is written with mode 0600, a POSIX permission that limits it to your user. On Windows that mode sets no access control list. The record has only the permissions it inherits from your data folder, which normally keep out other non-administrator users but are not the same guarantee.
  - It is written before the code runs.
  - Outputs stay with the plugin; the record holds only their digests and references.
  - If an output attach is interrupted, a `<record_id>.lock` file can remain beside the record and block further attaches. Delete it once nothing is attaching.

A container is only as isolated as its runtime and settings. A container with network access can send out whatever it can read. Host execution is not isolated at all: the code runs with your privileges and can read your files. Approve host runs only for code you would run yourself.

---

## Reporting Security Issues

If you discover a security vulnerability in Darnit:

1. **DO NOT** create a public GitHub issue
2. See [SECURITY.md](../SECURITY.md) for reporting instructions
3. Email security concerns to the maintainers listed there

---

## Additional Resources

- [OpenSSF Baseline Specification](https://baseline.openssf.org/)
- [Sigstore Documentation](https://docs.sigstore.dev/)
- [GitHub Token Permissions](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
- [OWASP Secure Coding Practices](https://owasp.org/www-project-secure-coding-practices-quick-reference-guide/)
