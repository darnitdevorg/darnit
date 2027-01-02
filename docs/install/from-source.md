# Install darnit from source

For users who want to **try an unreleased feature**, contribute to darnit, or run a specific commit/branch before it ships through one of the published channels ([PyPI](pypi.md), [container](container.md), [Homebrew](homebrew.md), [binary](binary.md), [Claude Code plugin](claude-code-plugin.md)).

There are two routes: install straight from the git URL with `uv tool install` (no clone), or clone the repository and work in the checkout. For `git` and `gh` requirements during live audits, see [Runtime prerequisites](README.md#runtime-prerequisites) (or [Environment Setup](../getting-started/environment-setup.md) for contributor setup).

## One-command setup

`scripts/quickstart.sh` does the steps on this page for you. It checks for git, offers to install uv and zizmor if they are missing, installs darnit with the dependency versions pinned in `uv.lock`, runs an OpenSSF Baseline level 1 test audit on a repository (`darnit audit`, a development/test run, not a compliance result), and offers to register the MCP server with Claude Code. It changes nothing in the audited repository.

From a checkout:

```bash
./scripts/quickstart.sh /path/to/your/repo
```

Without a checkout (the script clones darnit into `~/.local/share/darnit`):

```bash
curl -fsSL https://raw.githubusercontent.com/darnitdevorg/darnit/main/scripts/quickstart.sh -o quickstart.sh
less quickstart.sh    # read it before you run it
bash quickstart.sh /path/to/your/repo
```

Options: `--yes` answers yes to every prompt, `--all-levels` audits all Baseline levels, `--no-mcp` skips the Claude Code registration, and `--dir DIR` sets where darnit is cloned (relative or absolute path; resolved to an absolute path when linking `darnit`). `--help` lists them.

## Install from the git URL

```bash
uv tool install --python 3.12 git+https://github.com/darnitdevorg/darnit

darnit --version
darnit list        # openssf-baseline (64 controls), gittuf, amber
```

This installs the workspace root, the `darnit-mcp` package. It provides the `darnit` command and pulls in every workspace plugin. The package is `darnit-mcp`, but the command is `darnit`; there is no `darnit-mcp` command.

Pin a tag, branch or commit with `@`:

```bash
uv tool install --python 3.12 "git+https://github.com/darnitdevorg/darnit@<tag>"
```

Tags up to and including `v0.1.1` predate the root package's `darnit` command ([#621](https://github.com/darnitdevorg/darnit/issues/621)), so `uv tool install` fails on them with "No executables are provided by package `darnit-mcp`". To run any tag without installing it, use `uvx --from`:

```bash
uvx --python 3.12 --from "git+https://github.com/darnitdevorg/darnit@<tag>" darnit audit /path/to/repo
uvx --python 3.12 --from "git+https://github.com/darnitdevorg/darnit@<tag>" darnit serve --framework openssf-baseline   # MCP server
```

## Work in a clone

```bash
# 1. Clone the canonical repository
git clone https://github.com/darnitdevorg/darnit ~/Projects/darnit
cd ~/Projects/darnit

# 2. Optionally switch to a specific feature branch
git checkout <branch-name>

# 3. Install the workspace and its development dependencies
uv sync

# 4. Run darnit from the checkout
uv run darnit list
uv run darnit serve      # MCP server; OpenSSF Baseline by default
```

This is the contributor setup; see [CONTRIBUTING.md](../../CONTRIBUTING.md).

### Put a clone-backed `darnit` on PATH

To run `darnit` from anywhere while it runs your clone's code, install it as an editable `uv tool`:

```bash
uv tool install --python 3.12 \
  --editable packages/darnit \
  --with-editable packages/darnit-baseline \
  --with-editable packages/darnit-gittuf \
  --with-editable packages/darnit-amber

darnit list        # openssf-baseline (64 controls), gittuf, amber
```

The user-facing CLI lives in `packages/darnit/` (the `darnit-core` package), but it discovers compliance implementations via Python entry points exposed by sibling packages:

- `packages/darnit/` → the `darnit-core` framework (CLI, sieve, MCP server)
- `packages/darnit-baseline/` → the OpenSSF Baseline implementation
- `packages/darnit-gittuf/` → the gittuf plugin
- `packages/darnit-amber/` → the Amber (reproducibility) plugin

`darnit-core` does not depend on the plugins, so each `--with-editable` adds one to the same tool environment. Leave one out and `darnit list` does not show it.

Because the install is editable, switching branches in `~/Projects/darnit` immediately changes what `darnit` runs — no reinstall needed:

```bash
cd ~/Projects/darnit
git checkout feature-branch
darnit --version   # now runs the feature branch's code
```

The only time you need to reinstall is when the workspace dependency set itself changes (e.g., a new sibling package gets added to `packages/`, or pinned versions in any `pyproject.toml` change).

## Why `--python 3.12`?

darnit's workspace targets **Python 3.11 and 3.12** (see `requires-python` in each `pyproject.toml`). Newer Python versions (3.13, 3.14) may work but are not yet covered by darnit's CI matrix, and `tree-sitter-language-pack` doesn't ship wheels for them at the time of writing (see [#268](https://github.com/darnitdevorg/darnit/issues/268)). Pinning the tool venv to 3.12 avoids surprise build-from-source failures and matches what darnit's own CI runs against.

If your system default is 3.11 or 3.12 already, you can omit the flag.

## Running the MCP server

```bash
darnit serve --framework openssf-baseline
```

Or configure it as an MCP server in Claude Code:

```bash
# Recommended: use darnit's install command (writes ~/.claude.json).
# --from-source registers this checkout's darnit. Without it the entry runs
# the darnit-mcp release on PyPI through uvx, not this checkout.
darnit install --client claude-code --from-source

# Or register manually with the Claude Code CLI
claude mcp add --scope user darnit -- "$(which darnit)" serve --framework openssf-baseline
```

`--project` writes the absolute path of this checkout's venv into the repository's `.mcp.json`, so it is not recommended with `--from-source`; see `docs/SECURITY_GUIDE.md` on project-scoped registration.

## Uninstall

```bash
uv tool uninstall darnit-mcp     # installed from the git URL (or from PyPI)
uv tool uninstall darnit-core    # editable install from a clone
```

The clone in `~/Projects/darnit` stays on disk — remove it manually if you no longer want the source tree.

## See also

- [Installation overview](README.md) — decision tree for the published channels.
- [PyPI install](pypi.md) — `uv tool install darnit-mcp` and `uvx --from darnit-mcp darnit`.
- The [maintainer release runbook](../../packaging/README.md) — how releases get produced.
