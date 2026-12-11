# Installing darnit

darnit ships through five channels. Pick the one that matches your situation; each has its own page below with the exact commands and a verification recipe.

## Quick decision tree

| You are… | Use this channel | Page |
|---|---|---|
| A Python developer with Python 3.11 or 3.12 installed | **PyPI / pipx / uv** | [pypi.md](pypi.md) |
| Running darnit from a CI/CD pipeline | **Container image** (GHCR) | [container.md](container.md) |
| On macOS arm64 or Linux with Homebrew | **Homebrew** | [homebrew.md](homebrew.md) |
| Want a self-contained binary, no package manager | **Standalone binary** | [binary.md](binary.md) |
| A Claude Code user who wants `/darnit:darnit-audit` and the MCP server in one install | **Claude Code plugin** | [claude-code-plugin.md](claude-code-plugin.md) |
| Want to try an unreleased feature, contribute, or run a specific branch | **From source** (`uv tool install git+https://…`, or a clone) | [from-source.md](from-source.md) |
| Building your own darnit-compatible compliance plugin | (not an install path — see [`docs/packaging-plugins.md`](../packaging-plugins.md)) | — |

If you're not sure: **`uv tool install git+https://github.com/darnitdevorg/darnit`** puts `darnit` on PATH with every plugin ([from-source.md](from-source.md)), and **`uvx --from darnit-mcp darnit`** runs the PyPI release without installing it. The package is `darnit-mcp`; the command is `darnit`. `uv tool install darnit-mcp` and `pipx install darnit-mcp` need a release after 0.1.1, the first whose `darnit-mcp` declares the `darnit` command ([#621](https://github.com/darnitdevorg/darnit/issues/621)). The other channels exist because real-world environments have constraints (no Python, locked-down CI runners, brew-only macOS workflows, agent-first usage).

## Runtime prerequisites

Running a live audit requires the following tools on `PATH` (unless noted for your install channel):

- **`git`** — used for repository detection and git metadata checks.
- **`gh` ([GitHub CLI](https://cli.github.com/))** — used by controls that query the GitHub API; run `gh auth login` (or set `GH_TOKEN` / `GITHUB_TOKEN`) before auditing GitHub repositories.
- **Python 3.11 or 3.12** — required on the host for PyPI, source, shiv binary/Homebrew, and `uvx`/`pipx` plugin installs.

The [container image](container.md) bundles Python, `git`, and `gh`. All other channels use `git` and `gh` from your host environment. For contributor setup (forking, cloning, and `uv sync`), see [Environment Setup](../getting-started/environment-setup.md); for running audits and MCP integration, see the [Usage Guide](../USAGE_GUIDE.md).

## What's the same across all channels

- **One `darnit` command** on PATH after install. Evaluate a project with `darnit serve` (MCP server with agent skills) or `darnit harness` (CI and fleets); `darnit audit` and `darnit run` are development/test tools whose output is not a compliance result.
- **Same version, same artifact identity.** A release tag (`v0.1.0`) produces a Sigstore-signed PyPI wheel, a cosign-signed container image, four cosign-signed binaries, a Homebrew formula bump, and a Claude Code plugin zip — all derived from the same tagged commit. `darnit --version` reports the same string regardless of which channel installed it.
- **Verifiable signing identity.** Every channel ships with a signature you can verify back to `darnitdevorg/darnit`'s `release.yml` workflow. The exact verification command differs per channel; each page has it.

## What differs

| | PyPI | Container | Homebrew | Binary | Claude plugin |
|---|---|---|---|---|---|
| Needs Python on the host | ✅ 3.11+ | ❌ bundled | ❌ runs the binary | ✅ 3.11+ for shiv | ✅ for `uvx`/`pipx` |
| Needs a container runtime | ❌ | ✅ Docker/Podman | ❌ | ❌ | ❌ |
| Bundles `git` + `gh` | ❌ install separately | ✅ | ❌ install separately | ❌ install separately | ❌ (caller's env) |
| Auto-updates | `pip install -U` | `:latest` tag | `brew upgrade` | manual download | plugin update |
| Pre-release support | ✅ TestPyPI | ✅ `-rc` tags | ❌ stable only | ✅ marked pre-release | ❌ stable only |
| Multi-arch | ❌ pure-Python | ✅ amd64+arm64 | ✅ on supported OS+arch | ✅ macOS arm64, Linux amd64+arm64 | n/a |
| Apple Silicon (macOS arm64) | ✅ | ✅ | ✅ | ✅ | ✅ |
| Intel Macs (macOS amd64) | ✅ | ✅ (via emulation) | ❌ out of scope | ❌ out of scope | ✅ |
| Windows | partial (untested) | ✅ via WSL2 or container runtime | ❌ | ❌ | partial |

## Verifying signatures

Every install page has a "Verify" section with the exact command. The common shape:

```bash
# PyPI (PEP 740 attestations)
pypi-attestations verify pypi \
  --repository https://github.com/darnitdevorg/darnit \
  --provenance-file <provenance.json> \
  <wheel>

# Container / binary (cosign)
cosign verify[-blob] \
  --certificate-identity-regexp '^https://github\.com/darnitdevorg/darnit/' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  <artifact>
```

If any of these fail with "identity mismatch", **do not trust the artifact** — it may be tampered with or from an unofficial source.

## Partial releases

Occasionally a release will succeed on some channels and fail on others (PyPI succeeded, container build failed, etc.). When that happens:

- The successful channels stay published — they were signed correctly.
- A `release-failure` issue appears on the [upstream repo](https://github.com/darnitdevorg/darnit/labels/release-failure) naming the failed channel.
- The release notes include a per-channel timing table; channels that failed or exceeded the SC-007 budget are flagged.

If you're trying to use a channel that's behind, check the latest release notes and the `release-failure` label.

## See also

- [Usage Guide](../USAGE_GUIDE.md) — running audits, output formats, and MCP setup
- [Environment Setup](../getting-started/environment-setup.md) — contributor prerequisites and local workspace setup
- [Third-party plugin packaging guide](../packaging-plugins.md) — building your own darnit-compatible plugin
- [Maintainer release runbook](../../packaging/README.md) — for the team cutting releases
- [Recovery procedures](../../packaging/RECOVERY.md) — per-channel partial-failure recovery
