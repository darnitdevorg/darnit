# Darnit

> *"Darnit patches holes in your software - like darning a sock, but for code."*

**Darnit** is a pluggable compliance audit framework that helps projects conform to software engineering best practices. It provides infrastructure for running compliance audits, generating cryptographic attestations, and automating remediation workflows.

While security is a key focus, Darnit covers the full spectrum of software quality:
- **Security posture** - vulnerability management, access controls, threat modeling
- **Testing practices** - code review requirements, CI/CD quality gates, test coverage
- **Build reproducibility** - artifact signing, dependency pinning, release processes
- **Project governance** - maintainer documentation, contribution guidelines, response times
- **Documentation standards** - READMEs, changelogs, support information

This repository includes an MCP (Model Context Protocol) server for AI assistant integration, plus the OpenSSF Baseline implementation as the first supported standard.

## Features

- **Plugin Architecture**: Implement any compliance standard as a darnit plugin
- **Composition**: Assemble your organization's posture as a TOML-only mix of slices from other installed implementations — no forking, no Python ([quickstart](specs/013-plugin-composition/quickstart.md))
- **MCP Server**: Integrates with AI assistants (Claude, etc.) for interactive auditing
- **Automated Remediation**: Generate fixes for compliance gaps with dry-run support
- **Project Configuration**: Canonical `.project.yaml` for project metadata and documentation locations
- **Attestation Generation**: Create cryptographically signed in-toto attestations
- **STRIDE Threat Modeling**: (Alpha) Built-in security threat analysis — works best on Python web services (Flask, FastAPI, Django, MCP servers); Go/JavaScript and CLI tools have limited coverage today. See [Coverage scope](#threat-model-coverage-scope) below. To be used for basic drafting only.
- **CEL Expressions**: Flexible pass logic using Common Expression Language
- **Plugin Allow-List**: Operator configuration chooses which installed plugins darnit loads

## Included Implementation: OpenSSF Baseline

This repository includes `darnit-baseline`, an implementation of the [OpenSSF Baseline](https://baseline.openssf.org/) (OSPS v2026.02.19). The Baseline defines best practices for open source projects across security, quality, and governance:

- **64 Controls** across 3 maturity levels
- **8 Control Categories**: Access Control, Build & Release, Documentation, Governance, Legal, Quality, Security Architecture, Vulnerability Management
- **Automated Remediation** for common compliance gaps

The Baseline isn't just about security—it covers testing requirements, build processes, documentation standards, and project governance practices that make software more reliable and maintainable.

## Installation

Install the `darnit` command with [`uv`](https://docs.astral.sh/uv/):

```bash
uv tool install git+https://github.com/darnitdevorg/darnit

darnit audit /path/to/repo   # development/test run, not a compliance result
darnit serve      # MCP server mode; OpenSSF Baseline by default
```

The package is `darnit-mcp`; the command it installs is `darnit` (there is no
`darnit-mcp` command). To run darnit without installing it:

```bash
uvx --from darnit-mcp darnit audit /path/to/repo                                       # PyPI; test run
uvx --from "git+https://github.com/darnitdevorg/darnit@v0.2.0" darnit audit /path/to/repo  # a tag; test run
```

`uv tool install darnit-mcp` and `pipx install darnit-mcp` from PyPI work from 0.2.0,
the first release whose `darnit-mcp` provides the `darnit` command
([#621](https://github.com/darnitdevorg/darnit/issues/621)). See
[`docs/install/from-source.md`](docs/install/from-source.md) for pinning a tag,
[`docs/install/README.md`](docs/install/README.md) for the other channels and
[runtime prerequisites](docs/install/README.md#runtime-prerequisites), and
[`docs/USAGE_GUIDE.md`](docs/USAGE_GUIDE.md) for running audits and MCP integration.

To set up from source with one command (it offers to install uv, sets darnit up, and audits a repository), see [One-command setup](docs/install/from-source.md#one-command-setup).

> [!NOTE]
> Container, Homebrew, and standalone-binary channels are not published yet -
> tracked in [#229](https://github.com/darnitdevorg/darnit/issues/229).

To work on darnit itself (see [Environment Setup](docs/getting-started/environment-setup.md)):

```bash
git clone https://github.com/darnitdevorg/darnit
cd darnit
uv sync

uv run darnit audit /path/to/repo                  # test run, not a compliance result
uv run darnit serve --framework openssf-baseline   # MCP server mode
```
### Optional: Opengrep for taint analysis

The threat model generator can use [Opengrep](https://github.com/opengrep/opengrep)
(or Semgrep) to perform intra-procedural taint analysis, producing higher-confidence
findings with data-flow traces. Without it, the generator uses tree-sitter structural
analysis only — accurate but without taint confirmation.

Install via your platform's package manager (recommended — gets you a signed,
checksummed artifact rather than piping an unverified script into your shell):

```bash
# macOS / Linux with Homebrew
brew install opengrep

# Or pin a specific release directly from GitHub:
#   https://github.com/opengrep/opengrep/releases
# Download, verify the SHA-256 against the release notes, then place
# the binary on your PATH.

# Verify the install succeeded
opengrep --version
```

If you'd rather use Semgrep (also supported by darnit): `pipx install semgrep`.

### Threat-model coverage scope

The tree-sitter discovery pipeline is tuned for **web-service shapes**. What works well today:

| Project shape | Coverage |
|---|---|
| Python web service (Flask, FastAPI, Django, MCP server) | Best path — full STRIDE: routes, data stores, sinks, info-disclosure, elevation-of-privilege |
| JavaScript/Node service (Express-style) | Moderate — route registration + basic sink set |
| Go HTTP service (`net/http`, chi, gorilla) | Thin — HTTP route registration + `sql.Open` only |
| Go CLI built on [`spf13/cobra`](https://github.com/spf13/cobra), [`urfave/cli`](https://github.com/urfave/cli), or [`kingpin`](https://github.com/alecthomas/kingpin) | Moderate — command families discovered (including nested subcommands and `urfave/cli` / `kingpin` hooks), STRIDE assigned heuristically by import set; `needs reviewer attention` marker on every finding ([feature 014](specs/014-cobra-threat-model/spec.md), [#262](https://github.com/darnitdevorg/darnit/issues/262)) |
| Go gRPC services (`google.golang.org/grpc`) | Moderate — `Register<Service>Server` and `grpc.NewServer` interceptor/TLS options discovered (generated `*.pb.go` / `*_grpc.pb.go` and `*_test.go` excluded); heuristic STRIDE (`needs reviewer attention`) |
| Go message consumers (Kafka, NATS, AWS SQS, Google Pub/Sub) | Moderate — import-gated consumer/subscription registrations grouped by transport and topic/subject; heuristic STRIDE (`needs reviewer attention`); dynamic/reflection-based subscriptions remain unsupported |
| YAML / GitHub Actions workflows | Some — overly-broad permissions and similar config issues |
| Python CLI frameworks (argparse, click, typer) | Not modeled — sibling to the Go cobra work ([#264](https://github.com/darnitdevorg/darnit/issues/264)) |
| Crypto/signing **client** libraries (sigstore-python, in-toto) | Out of scope — these call out rather than receive; entry-point queries don't fire |
| Systems software, daemons, libraries, ML pipelines | Not modeled |

If your project doesn't match a supported shape, the generator will still write a report — but it will likely show "Total findings: 0" because no entry points were discovered. That's a coverage gap on our side, not a clean bill of health. Expanding the query set is [tracked in our issue tracker](https://github.com/darnitdevorg/darnit/issues?q=is%3Aissue+threat-model+coverage).

For details on the multi-file report layout, reviewing findings, and recording mitigation decisions in `.project/threatmodel/mitigations.yaml`, see the [Threat Model Review Guide](docs/threat-model-guide.md).

## How to Use Darnit

Darnit's product path is **skills invoking MCP tools inside a coding agent** (Claude Code today; other clients coming). You do not call `darnit audit` on the CLI as a daily-use interface -- that command exists for local iteration on framework code and quick sanity checks, not as the front door.

### The product path: skills + MCP

1. Install darnit's MCP config and skills into your coding-agent client:
   ```bash
   darnit install                     # global (Claude Code default)
   darnit install --project           # per-project (.mcp.json + .claude/skills/)
   darnit install --client claude-desktop
   ```
2. Restart the client. Skills appear as slash commands.
3. Invoke a skill in your agent -- for OpenSSF Baseline audits:
   ```
   /darnit-audit
   ```
   The skill orchestrates darnit's MCP tools behind the scenes: it runs the audit, handles PENDING_LLM consultations, calls remediation tools, generates attestations, and pulls in project context from `.project/project.yaml`. You reason about the results conversationally; you do not shell out.

See [`docs/getting-started/using-skills.md`](docs/getting-started/using-skills.md) for the full skill catalog, install-target matrix, and multi-repo / profile-selection details.

### The CLI: dev + debug scaffolding

Two surfaces evaluate a project: `darnit serve` (the MCP server the skills talk to) and `darnit harness` (the headless driver for CI and fleets, which dispatches model judgments itself). `darnit audit` and `darnit run` are development and test tools: they run controls without resolving model judgments, so checks that need one stay pending, and their output is labeled `run_mode: deterministic-test`. It is not a compliance result: these commands never report a level as compliant and produce no attestation.

| Command | Intended use | Not for |
|---------|--------------|---------|
| `darnit serve` | The MCP server your coding agent connects to. Started automatically by the client's MCP integration. | Direct interactive use. |
| `darnit harness` | Headless audit driver with in-band LLM dispatch and pluggable question resolvers, for CI and fleets. | Daily-driver interactive use (invoke via a skill instead). |
| `darnit audit` | Testing handlers, passes, and controls against one repository while iterating on framework or TOML controls. | Evaluating a project: its output is not a compliance result. |
| `darnit run` | Testing the audit, context, and remediation workflow, e.g. CI regression and parity tests. | Evaluating a project: its output is not a compliance result. |

If you're evaluating darnit and just want to see something happen: `uv run darnit audit /path/to/repo` will print a test report, not a compliance result. If you're actually using darnit on real projects: install the skills, or use `darnit harness` in CI.

### Direction of travel

RFC-0001 (`docs/rfcs/0001-core-rearchitecture.md`) formalizes this split: the harness driver (Stage 1+) is the runtime that skills call into, and CLI commands become thin adapters around the harness rather than parallel entry points. When Stage 1 fully lands, the skills path gets more capable (in-band LLM dispatch, question resolvers) and the CLI stays at parity for the sanity-check use case.

## Quick Start

The examples below show the MCP tool signatures that the `/darnit-audit` skill calls under the hood. In normal use you invoke the skill and never see these directly. They're useful for embedding darnit in your own tooling or debugging what the skill orchestrates.

### Run an Audit

```python
# Audit a repository against OpenSSF Baseline
audit_openssf_baseline(
    local_path="/path/to/repo",
    level=3  # Check all maturity levels
)
```

### Generate Attestation

```python
# Create a signed compliance attestation
generate_attestation(
    local_path="/path/to/repo",
    sign=True
)
```

### Remediate Issues

```python
# Preview (the default): planned files, platform changes, and their digests
remediate_audit_findings(
    local_path="/path/to/repo",
    categories=["governance", "vulnerability_management"],
)

# Apply, passing only the digests the person approved
remediate_audit_findings(
    local_path="/path/to/repo",
    categories=["governance", "vulnerability_management"],
    dry_run=False,
    approve=["sha256:..."],
)
```

Platform changes read the current settings first, change only what a control requires, never weaken an existing setting, and need approval of the exact change by default (operator configuration `[remediation]`). Each control reports an outcome (`fixed` only when something changed and a re-check passes). See the [Security Guide](docs/SECURITY_GUIDE.md#remediation-safety).

## Architecture

For a detailed architecture overview with diagrams, see the [Framework Development Guide](docs/getting-started/framework-development.md).

The project uses a plugin architecture with two main packages:

| Package | Description |
|---------|-------------|
| `darnit` | Core framework — plugin system, sieve pipeline, configuration, MCP server |
| `darnit-baseline` | OpenSSF Baseline implementation — 64 controls across 3 maturity levels |

## Project Configuration

The `.project.yaml` file is the canonical source of truth for your project's metadata and documentation locations.

**NOTE:** This is a stopgap solution until CNCF's `.project/` specification is fleshed out a bit more. This `.project.yaml` is based on what has been made available for `.project/` along with additional information for Baseline conformance.

### Example `.project.yaml`

```yaml
schema_version: "0.1"

project:
  name: my-project
  type: software

# Security
security:
  policy:
    path: SECURITY.md
  threat_model:
    path: docs/THREAT_MODEL.md

# Governance
governance:
  maintainers:
    path: MAINTAINERS.md
  contributing:
    path: CONTRIBUTING.md

# Legal
legal:
  license:
    path: LICENSE
  contributor_agreement:
    type: dco

# CI/CD and Quality
ci:
  provider: github
  github:
    workflows:
      - .github/workflows/ci.yml
      - .github/workflows/release.yml

# Build & Release
build:
  reproducible: true
  signing:
    enabled: true
```

### Configuration Tools

```python
# Create .project/darnit.yaml when .project/ is absent (seeds no values)
init_project_config(local_path="/path/to/repo")

# Get current configuration
get_project_config(local_path="/path/to/repo")

# List what needs a person's answer (writes nothing; detected values are
# shown only as labelled, unconfirmed candidates)
get_pending_data(local_path="/path/to/repo")

# Record the person's answers, with who confirmed and when
confirm_project_data(
    local_path="/path/to/repo",
    owner="my-org",
    repo="my-repo",
    has_releases=True,
    ci_provider="github"
)
```

## Creating a Plugin

To create a new compliance implementation, start with the [**third-party plugin packaging guide**](docs/packaging-plugins.md) — it walks through `pyproject.toml`, entry points, the `ComplianceImplementation` protocol, the TOML control schema, signing, and distribution end-to-end. A minimal worked example lives at [`packages/darnit-hello/`](packages/darnit-hello/); copy it as a starting point.

For implementation-level details (Python control handlers, custom MCP tools, remediation patterns), see the [Implementation Development Guide](docs/getting-started/implementation-development.md) and the [step-by-step tutorial](docs/tutorials/create-new-implementation.md).

**If your "implementation" is really a curated mix of existing ones** — e.g., "OpenSSF Baseline levels 1–2 + three named SLSA controls + four of our own" — see the [composition quickstart](specs/013-plugin-composition/quickstart.md). Composition is TOML-only; you don't write Python composition code, and upstream sources stay upgrade-current automatically.

## Available MCP Tools

### Audit Tools
- `audit_openssf_baseline` - Run compliance audit
- `list_org_repos` - List repositories in a GitHub org or user account
- `audit_org` - Audit a single repository from a GitHub org
- `list_available_checks` - List all available controls
- `generate_attestation` - Create signed attestation

### Configuration Tools
- `init_project_config` - Create an empty `.project/darnit.yaml` when `.project/` is absent
- `get_project_config` - Get current configuration
- `get_pending_data` - List context that needs a person's answer
- `confirm_project_data` - Record a person's answers as confirmed project context

### Remediation Tools
- `remediate_audit_findings` - Preview fixes for compliance gaps; apply the approved ones
- `create_security_policy` - Generate SECURITY.md
- `enable_branch_protection` - Preview or apply branch protection on the default branch (only tightens)

### Git Workflow Tools
- `create_remediation_branch` - Create a branch for fixes
- `commit_remediation_changes` - Commit only the files the remediation run wrote
- `create_remediation_pr` - Push the remediation branch and open a pull request
- `get_remediation_status` - Check git status

### Analysis Tools
- `generate_threat_model` - STRIDE threat analysis

### Testing Tools
- `create_test_repository` - Create a repo that fails all controls (for testing)

## OSPS Control Categories

| Prefix | Category | Focus Area |
|--------|----------|------------|
| OSPS-AC | Access Control | Branch protection, authentication, authorization |
| OSPS-BR | Build & Release | Reproducible builds, artifact signing, CI/CD pipelines |
| OSPS-DO | Documentation | README quality, changelogs, support information |
| OSPS-GV | Governance | Maintainer documentation, contribution guidelines, response times |
| OSPS-LE | Legal | Licensing, contributor agreements (DCO/CLA) |
| OSPS-QA | Quality | Code review requirements, testing, static analysis |
| OSPS-SA | Security Architecture | Threat modeling, secure design principles |
| OSPS-VM | Vulnerability Management | Dependency scanning, CVE handling, security advisories |

## Using with Claude Code

Darnit provides an MCP (Model Context Protocol) server that integrates with AI assistants like Claude Code. This allows Claude to run compliance audits, generate attestations, and apply remediations directly.

### Quick Setup

Add the darnit MCP server to your Claude Code settings:

**Option 1: Global settings** (`~/.claude.json`):

```json
{
  "mcpServers": {
    "openssf-baseline": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/darnit", "darnit", "serve", "--framework", "openssf-baseline"]
    }
  }
}
```

**Option 2: Project settings** (`.mcp.json` in your repo):

```json
{
  "mcpServers": {
    "openssf-baseline": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/darnit", "darnit", "serve", "--framework", "openssf-baseline"]
    }
  }
}
```

**Option 3: Using uvx** (from PyPI; the package is `darnit-mcp`, the command is `darnit`):

```json
{
  "mcpServers": {
    "openssf-baseline": {
      "command": "uvx",
      "args": ["--from", "darnit-mcp", "darnit", "serve", "--framework", "openssf-baseline"]
    }
  }
}
```

### Verifying the Connection

After adding the configuration, restart Claude Code. You should see darnit tools available:

```
/mcp
```

This will show available MCP servers including `darnit` with tools like:
- `audit_openssf_baseline`
- `remediate_audit_findings`
- `generate_attestation`
- etc.

### Example Usage in Claude Code

Once configured, you can ask Claude to:

```
Audit this repository for OpenSSF Baseline compliance
```

```
Fix the failing security controls
```

```
Generate a signed attestation for this project
```

### Creating Custom Frameworks

You can create your own compliance framework by:

1. **Create a framework package** with entry points (see [Creating a Plugin](#creating-a-plugin))

2. **Define your framework in TOML** (`my-framework.toml`):

```toml
[metadata]
name = "my-framework"
display_name = "My Framework"
version = "1.0.0"

[mcp]
name = "my-framework"
description = "My compliance framework"

[mcp.tools.audit_my_framework]
handler = "my_package.tools:audit"
description = "Run compliance audit"

[controls."MY-01.01"]
name = "MyFirstControl"
description = "Description of the control"
tags = { level = 1 }
```

3. **Configure Claude Code to use your framework**:

```json
{
  "mcpServers": {
    "my-framework": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/my-framework", "darnit", "serve", "/path/to/my-framework.toml"]
    }
  }
}
```

### Environment Variables

The MCP server respects these environment variables:

| Variable | Description | Default |
|----------|-------------|---------|
| `GITHUB_TOKEN` | GitHub API token for repo checks | From `gh auth` |

### Audit Cache Lifetime

Full-audit results expire after 3,600 seconds by default. To change this, set a
positive integer in operator configuration (`~/.config/darnit/config.toml`, or
the file named by `--operator-config`):

```toml
schema_version = 1

[cache]
ttl_seconds = 300
```

Use a shorter lifetime for checks of external state, such as GitHub settings,
scan results or LLM evaluations; use a longer lifetime for static file and pattern
checks. Version, framework, level, target, commit and dirty-state checks still
apply. This setting applies across frameworks and is separate from
`[stores.cache]`, which chooses where cached results are stored. Repository
configuration and environment variables cannot override the lifetime; per-control
overrides and disabling expiry are not supported.

See [Audit cache](docs/audit-cache.md) for storage, invalidation and concurrency details.

## Security

Darnit is designed with security in mind. Key security features include:

- **Module Path Policy**: A configured `module:attribute` handler reference resolves only to `darnit` or a package registered under the `darnit.implementations` entry points
- **Dry-Run Mode**: All remediation actions support dry-run to preview changes before applying
- **Sigstore Attestations**: Cryptographically signed compliance attestations with transparency logging
- **Plugin Allow-List**: Operator configuration chooses which installed plugins darnit loads

### Plugin Security

darnit does not verify plugin signatures. Installing a plugin package is the decision to trust its code, so verify packages when you install them (for example with pip or uv and PEP 740 attestations). To restrict which installed plugins darnit loads, list them in operator configuration (`~/.config/darnit/config.toml`, or the file named by `--operator-config`):

```toml
[plugins]
allowed = ["openssf-baseline"]
```

A plugin left out of `allowed` is not loaded by `darnit audit`, `run`, `harness`, or `serve`.

### Quick Security Checklist

- [ ] Use fine-grained GitHub tokens with minimal permissions
- [ ] Always use `dry_run=True` first when remediating
- [ ] Review `.project/` changes (not-applicable claims) in pull requests
- [ ] Ship custom handler modules in a package registered under `darnit.implementations`
- [ ] Install plugins only from sources you trust, and list the ones darnit should load in `[plugins] allowed`

For comprehensive security guidance, see [docs/SECURITY_GUIDE.md](docs/SECURITY_GUIDE.md).

To report security vulnerabilities, see [SECURITY.md](SECURITY.md).

## Audit cache

See the [audit cache guide](docs/audit-cache.md) for cache locations, expiry,
invalidation, configuration, and concurrency limits.

## Development

For contributor setup and development workflow, see the [Getting Started Guide](GETTING_STARTED.md).

## Governance

The darnit Project has been established as Darnit a Series of LF Projects, LLC, and is governed by a Technical Steering Committee (TSC). See the [Charter](CHARTER.md) for the binding governance rules, the [TSC roster](TECHNICAL-STEERING-COMMITTEE.md) for current voting members, and [GOVERNANCE.md](GOVERNANCE.md) for roles, TSC membership process, and operational guidance (PR process, releases, contact).

## License

Apache-2.0
