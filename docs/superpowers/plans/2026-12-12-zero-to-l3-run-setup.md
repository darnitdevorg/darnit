# Zero to L3: Run Setup and First Run Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create a fresh public copy of a reference project in a test GitHub organization from its pre-compliance commit, with an isolated darnit session ready to run `/darnit-comply` against it, then run it once with a person and record every gap.

**Architecture:** One script, `scripts/l3_run.py`, reads the reference projects already defined in `scripts/comply_replay.toml`, creates the copy on GitHub, and writes a run directory (isolated darnit HOME, operator configuration, skills plugin, MCP configuration, launcher, answers for the copy). Pure helpers are unit tested; the network part has a `--dry-run` that prints every command. The run itself is driven by a person; its findings go into a gap log under `docs/design/zero-to-l3-runs/`.

**Tech Stack:** Python 3.11+ (stdlib only: `tomllib`, `json`, `subprocess`, `argparse`, `dataclasses`), `gh` CLI, `git`, pytest.

**Spec:** `docs/design/zero-to-l3.md` (approved 2026-12-12). This plan covers its deliverables 1 and 2 (setup, first run and gap log). Deliverables 3 to 6 are separate Spec Kit features, ordered by the gap log (Task 5).

## Global Constraints

- Work in a worktree created from `upstream/main`, never in the main checkout. Branch: `l3-run-setup`.
- Commits end with `Assisted-by: Claude:claude-opus-5-5`. Never `Co-Authored-By`, never `Signed-off-by` / `git commit -s`, no session URLs.
- ASCII only in every file.
- Platform writes happen only in the test organization. The script refuses an organization equal to the reference's `owner`.
- No secrets in any file. The GitHub token is fetched at launch by the launcher and passed only to darnit's environment.
- Every darnit process the run starts gets its own `HOME` and `XDG_*` (macOS keeps darnit data under `~/Library`, so `XDG_*` alone is not enough).
- Copies are public: GitHub branch protection and rulesets are not available on private repositories of a free organization, and the platform controls need them.
- Answers describe the copy, not the original (spec, "Answers describe the copy").
- Run pytest as: `env -u ANTHROPIC_API_KEY -u GH_TOKEN -u GITHUB_TOKEN HOME=$(mktemp -d) ANTHROPIC_CONFIG_DIR=$(mktemp -d) uv run pytest tests/scripts/test_l3_run.py -v`.
- Nothing is pushed to darnitdevorg or a PR opened without the maintainer's say-so.

## Review Focus

1. A run started from a machine with a real `~/.config/darnit/config.toml`: darnit must read the run's operator configuration, not the person's. Test in Task 1 (`test_mcp_config_isolates_home`).
2. The local clone's `origin` pointing anywhere but the test-organization copy, so darnit's remediation PR lands on the real project. Test in Task 2 (`test_plan_actions_push_only_to_copy`) plus the post-clone check.
3. Re-running in the same second, or a leftover repository with the same name: create must refuse, not reuse. Test in Task 2 (`test_plan_actions_refuses_source_org`, and the existence check in `create_run`).
4. A token ending up in a run-directory file. Test in Task 1 (`test_rendered_files_contain_no_token`).
5. Required status checks that never report on a pull request (wtf-frontend at 939e838 has no `pull_request` workflows): branch protection requiring them blocks every PR. Handled by defaulting the copy's answer to an empty list and logging it as a known gap (Task 3, Task 5).

---

### Task 0: Prerequisites (the maintainer, once)

Not code. Without these the run cannot reach the platform controls.

- [ ] **Step 1:** Create a free GitHub organization for test runs (name is the maintainer's choice; call it `$L3_ORG` below). Require two-factor authentication for members in its settings only when the run asks for it: OSPS-AC-01.01 is one of the controls darnit should drive.
- [ ] **Step 2:** Give the maintainer's `gh` login the scopes the run needs: `gh auth refresh -s repo,workflow,read:org,delete_repo`. (`workflow` lets darnit push workflow files; `delete_repo` is only for cleaning up old runs by hand.)
- [ ] **Step 3:** Verify: `gh api orgs/$L3_ORG --jq .login` prints the org.

There is no second account: controls that need more than one maintainer are deferred (spec, "One maintainer").

---

### Task 1: Pure helpers for the run directory

**Files:**
- Create: `scripts/l3_run.py`
- Test: `tests/scripts/test_l3_run.py`

**Interfaces:**
- Consumes: `scripts/comply_replay.toml` (`[references.<name>]` with `url`, `commit`, `owner`, `repo`, `framework`, `[references.<name>.answers]`).
- Produces:
  - `REFERENCES_TOML: Path` (= `Path(__file__).with_name("comply_replay.toml")`)
  - `@dataclass(frozen=True) class Reference: name: str; url: str; commit: str; owner: str; framework: str; answers: dict`
  - `load_reference(name: str, path: Path = REFERENCES_TOML) -> Reference` (raises `KeyError` naming the reference if absent)
  - `run_repo_name(project: str, now: datetime) -> str` -> `f"{project}-l3-{now:%Y%m%d-%H%M%S}"`
  - `copy_answers(base: dict, *, maintainers: list[str], security_contact: str, required_status_checks: list[str]) -> dict` (returns a new dict; the three keys replaced, every other key kept)
  - `operator_config_toml(identity: str) -> str`
  - `launcher_script(darnit_bin: Path, real_home: Path) -> str`
  - `mcp_config(run_dir: Path) -> dict`
  - `start_script(run_dir: Path) -> str`
  - `DISALLOWED_TOOLS: tuple[str, ...] = ("mcp__darnit__create_test_repository",)`

- [ ] **Step 0: Worktree, and commit the design and this plan**

Create the worktree on branch `l3-run-setup` from `upstream/main`, copy in `docs/design/zero-to-l3.md` and this plan from the main checkout (where they were written, uncommitted), and commit them first: they are public along with the code.

```bash
git add docs/design/zero-to-l3.md docs/superpowers/plans/2026-12-12-zero-to-l3-run-setup.md
git commit -m "docs: design and plan for the zero-to-L3 end-to-end run" -m "Assisted-by: Claude:claude-opus-5-5"
```

- [ ] **Step 1: Write the failing tests**

```python
from datetime import datetime
from pathlib import Path

import pytest
import tomllib

from scripts.l3_run import (
    DISALLOWED_TOOLS, copy_answers, launcher_script, load_reference, mcp_config,
    operator_config_toml, run_repo_name, start_script,
)

def test_load_reference_wtf_frontend():
    ref = load_reference("wtf-frontend")
    assert ref.commit == "939e838"
    assert ref.owner == "whiskeytastingfoundation"
    assert ref.framework == "openssf-baseline"
    assert ref.answers["governance_model"] == "bdfl"

def test_load_reference_unknown():
    with pytest.raises(KeyError, match="nope"):
        load_reference("nope")

def test_run_repo_name():
    assert run_repo_name("wtf-frontend", datetime(2026, 12, 12, 15, 30, 5)) == "wtf-frontend-l3-20261212-153005"

def test_copy_answers_replaces_only_copy_specific_keys():
    base = {"maintainers": ["@a"], "security_contact": "x@example.com",
            "required_status_checks": ["DCO"], "governance_model": "bdfl"}
    out = copy_answers(base, maintainers=["@me", "@approver"], security_contact="me@real.dev",
                       required_status_checks=[])
    assert out == {"maintainers": ["@me", "@approver"], "security_contact": "me@real.dev",
                   "required_status_checks": [], "governance_model": "bdfl"}
    assert base["maintainers"] == ["@a"]  # input not mutated

def test_operator_config_trusts_only_the_copy():
    cfg = tomllib.loads(operator_config_toml("github.com/l3org/wtf-frontend-l3-20261212-153005"))
    assert cfg["schema_version"] == 1
    assert cfg["trust"]["repos"] == ["github.com/l3org/wtf-frontend-l3-20261212-153005"]
    assert cfg["remediation"] == {"platform": "prompt", "high_impact": "prompt"}

def test_mcp_config_isolates_home(tmp_path: Path):
    server = mcp_config(tmp_path)["mcpServers"]["darnit"]
    home = str(tmp_path / "darnit-home")
    assert server["command"] == str(tmp_path / "darnit-gh.sh")
    assert server["args"] == ["serve", "--framework", "openssf-baseline"]
    assert server["env"] == {"HOME": home, "XDG_CONFIG_HOME": f"{home}/.config",
                             "XDG_DATA_HOME": f"{home}/.local/share", "XDG_CACHE_HOME": f"{home}/.cache",
                             "GH_CONFIG_DIR": f"{home}/gh"}

def test_start_script_runs_in_repo_and_disallows_only_test_repo_tool(tmp_path: Path):
    s = start_script(tmp_path)
    assert f'cd "{tmp_path}/repo"' in s
    assert "env -u GH_TOKEN -u GITHUB_TOKEN claude" in s
    assert "--strict-mcp-config" in s and "--setting-sources project" in s
    assert DISALLOWED_TOOLS == ("mcp__darnit__create_test_repository",)
    assert "create_remediation_pr" not in s and "enable_branch_protection" not in s

def test_rendered_files_contain_no_token(tmp_path: Path):
    text = launcher_script(Path("/x/.venv/bin/darnit"), Path("/Users/me")) + start_script(tmp_path)
    assert "gh auth token" in text
    for prefix in ("ghp_", "gho_", "github_pat_", "GH_TOKEN=gh"):
        assert prefix not in text
```

- [ ] **Step 2: Run to verify they fail**

Run: the pytest command from Global Constraints. Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.l3_run'`.

- [ ] **Step 3: Implement the helpers in `scripts/l3_run.py`**

Module docstring states purpose and usage like `scripts/comply_replay.py`. Copy the rendered shapes from the existing demo builder (scratchpad `mkdemo.sh`, reproduced here as the values to emit):
- `operator_config_toml`: `schema_version = 1`, `[trust] repos = [identity]`, `[remediation] platform = "prompt"`, `high_impact = "prompt"` (the copy is real, so platform changes are prompted, not manual).
- `launcher_script`: bash; `t=$(env -u GH_CONFIG_DIR -u XDG_CONFIG_HOME HOME="<real_home>" gh auth token 2>/dev/null) || { echo "darnit-gh: gh auth token failed" >&2; exit 1; }`, `export GH_TOKEN=$t`, `exec "<darnit_bin>" "$@"`.
- `start_script`: bash; `cd "<run_dir>/repo"`, then `exec env -u GH_TOKEN -u GITHUB_TOKEN claude --setting-sources project --strict-mcp-config --mcp-config "<run_dir>/mcp.json" --plugin-dir "<run_dir>/plugin" --disallowedTools <DISALLOWED_TOOLS...> "$@"`.

- [ ] **Step 4: Run to verify they pass**

Run: the pytest command. Expected: 8 passed.

- [ ] **Step 5: Lint and commit**

```bash
uv run ruff check scripts/l3_run.py tests/scripts/test_l3_run.py && uv run ruff format --check scripts/l3_run.py tests/scripts/test_l3_run.py
git add scripts/l3_run.py tests/scripts/test_l3_run.py
git commit -m "test: add run-directory helpers for the zero-to-L3 run" -m "Assisted-by: Claude:claude-opus-5-5"
```

---

### Task 2: `create` command: the copy on GitHub and the run directory

**Files:**
- Modify: `scripts/l3_run.py`
- Test: `tests/scripts/test_l3_run.py`

**Interfaces:**
- Consumes: everything Task 1 produces.
- Produces:
  - `plan_actions(org: str, name: str, ref: Reference, workdir: Path) -> list[list[str]]` (argv lists, in order; raises `ValueError` when `org.lower() == ref.owner.lower()`)
  - `create_run(org: str, project: str, maintainers: list[str], security_contact: str, root: Path, *, dry_run: bool, now: datetime) -> Path` (returns the run directory)
  - CLI: `uv run python scripts/l3_run.py create --org ORG --project wtf-frontend --maintainer @LOGIN [--maintainer ...] --security-contact EMAIL [--root ~/.local/share/darnit-l3] [--dry-run]`

- [ ] **Step 1: Write the failing tests**

```python
from scripts.l3_run import Reference, plan_actions

REF = Reference(name="wtf-frontend", url="https://github.com/whiskeytastingfoundation/wtf-frontend.git",
                commit="939e838", owner="whiskeytastingfoundation", framework="openssf-baseline", answers={})

def test_plan_actions_push_only_to_copy(tmp_path):
    acts = plan_actions("l3org", "wtf-frontend-l3-20261212-153005", REF, tmp_path)
    copy_url = "https://github.com/l3org/wtf-frontend-l3-20261212-153005.git"
    assert acts[0] == ["gh", "repo", "create", "l3org/wtf-frontend-l3-20261212-153005", "--public",
                       "--description", "darnit zero-to-L3 run copy of wtf-frontend at 939e838"]
    pushes = [a for a in acts if a[:2] == ["git", "push"] or (len(a) > 3 and a[3] == "push")]
    assert pushes and all(copy_url in a for a in pushes)
    assert not any("whiskeytastingfoundation/wtf-frontend.git" in " ".join(a) and "push" in a for a in acts)
    assert acts[-1] == ["git", "clone", "--quiet", copy_url, str(tmp_path / "repo")]

def test_plan_actions_refuses_source_org(tmp_path):
    with pytest.raises(ValueError, match="source"):
        plan_actions("WhiskeyTastingFoundation", "x", REF, tmp_path)
```

- [ ] **Step 2: Run to verify they fail**

Expected: FAIL with `ImportError: cannot import name 'plan_actions'`.

- [ ] **Step 3: Implement `plan_actions` and `create_run`**

`plan_actions` returns, in order: `gh repo create` (as tested); `git clone --quiet <ref.url> <workdir>/source`; `git -C <workdir>/source push --quiet <copy_url> <ref.commit>:refs/heads/main`; `gh api -X PATCH repos/<org>/<name> -f default_branch=main`; `git clone --quiet <copy_url> <workdir>/repo` (as tested).

`create_run`:
1. `name = run_repo_name(project, now)`; `run_dir = root / name`; refuse if `run_dir` exists or `gh repo view <org>/<name>` succeeds.
2. With `dry_run`, print each action joined with spaces and the files it would write, then return without touching the network or disk.
3. Otherwise run each action with `subprocess.run(..., check=True)`, then verify `git -C <run_dir>/repo remote get-url origin` equals the copy URL (stop with an error otherwise), and remove `<workdir>/source`.
4. Write: `darnit-home/.config/darnit/config.toml` (mode 0600, dir 0700), `plugin/skills/` copied from `packages/darnit/src/darnit/skills`, `plugin/.claude-plugin/plugin.json` (`{"name": "darnit", "version": "0.0.0-l3run", "description": "darnit skills at <darnit short sha>"}`), `mcp.json`, `darnit-gh.sh` (0700), `start.sh` (0755), `answers.json` (from `copy_answers(ref.answers, maintainers=..., security_contact=..., required_status_checks=[])`), `run.json` (`org`, `repo`, `source_url`, `commit`, `darnit_commit` from `git rev-parse HEAD` of this checkout, `created_at` ISO 8601 UTC).
5. Print the run directory and `<run_dir>/start.sh`.

`darnit_bin` is `Path(sys.executable).parent / "darnit"`; `real_home` is `Path.home()`.

- [ ] **Step 4: Run tests**

Expected: 10 passed.

- [ ] **Step 5: Dry run, then a real create (the maintainer's org from Task 0)**

Run: `uv run python scripts/l3_run.py create --org $L3_ORG --project wtf-frontend --maintainer @mlieberman85 --security-contact <real address> --dry-run`
Expected: five actions printed, no repository created (`gh repo list $L3_ORG` unchanged).

Then the same without `--dry-run`. Expected:
- `gh repo view $L3_ORG/<name> --json visibility,defaultBranchRef --jq '.visibility, .defaultBranchRef.name'` prints `PUBLIC` and `main`.
- `git -C <run_dir>/repo log --oneline -1` shows `939e838`.
- `grep -rE 'ghp_|gho_|github_pat_' <run_dir> --include='*.json' --include='*.sh' --include='*.toml'` prints nothing.
- In `/Users/mlieberman/Projects/darnit`, `git remote` still lists `marc-cn origin upstream`.

- [ ] **Step 6: Commit**

```bash
git add scripts/l3_run.py tests/scripts/test_l3_run.py
git commit -m "feat(scripts): create a zero-to-L3 run copy and session" -m "Assisted-by: Claude:claude-opus-5-5"
```

---

### Task 3: Run procedure and gap log format

**Files:**
- Create: `docs/design/zero-to-l3-runs/README.md`

- [ ] **Step 1: Write the procedure and the gap log format**

The README holds: how to create a run (Task 2's command); how to start it (`<run_dir>/start.sh`, optionally `--model claude-opus-5-5`); what the person does (`/darnit-comply`, answer what is true of the copy, approve or decline each preview, decline platform changes that need more than one maintainer such as required approvals, merge each PR); how to capture the end state (step 3 below); and the gap log format:

One file per run, `docs/design/zero-to-l3-runs/YYYY-MM-DD-<project>.md`, with a header (run repo, source commit, darnit commit, model) and two tables:
- **Stalls:** `# | flow step (1-10, spec "The flow") | what happened | what the person had to do | gap id`
- **Controls not PASS at the end:** `control | level | final status | why | gap id`

and a **Gaps** list: `G<n>: <one line> | blocks: <controls> | where: darnit framework / darnit-baseline / skills / run setup | kind: spec change / check / bug / setup | known from spec: yes/no | deferred: yes/no`.

Seed the Gaps list of every run log with the gaps the spec already names, marked `known from spec: yes`: person attestation of manual-only controls; confirmations live in `.project/`; advance acceptance; recording found locations; required status checks before any PR check exists (Review Focus 5); controls that need more than one maintainer (`deferred: yes`).

- [ ] **Step 2: Commit**

```bash
git add docs/design/zero-to-l3-runs/README.md
git commit -m "docs: add the zero-to-L3 run procedure and gap log format" -m "Assisted-by: Claude:claude-opus-5-5"
```

---

### Task 4: First interactive run on wtf-frontend

The maintainer drives; the agent observes, answers questions about darnit, and records. Costs model tokens on the maintainer's login.

- [ ] **Step 1:** Create a fresh run (Task 2's command, not `--dry-run`). Use a new run even if Task 2 already created one, so the log describes an untouched start.
- [ ] **Step 2:** The maintainer runs `<run_dir>/start.sh`, then `/darnit-comply`, and works through it to the end or until it cannot go further, merging each remediation PR. Decline the required-approvals platform change in the preview: with one maintainer it would block every merge.
- [ ] **Step 3:** Capture the end state from the same isolated darnit HOME: `cd <run_dir>/repo && env -u GH_TOKEN -u GITHUB_TOKEN HOME=<run_dir>/darnit-home XDG_CONFIG_HOME=<run_dir>/darnit-home/.config XDG_DATA_HOME=<run_dir>/darnit-home/.local/share XDG_CACHE_HOME=<run_dir>/darnit-home/.cache <run_dir>/darnit-gh.sh audit . --framework openssf-baseline --repo github.com/$L3_ORG/<name> --output json --no-fail > <run_dir>/final-audit.json`. This audit is a measurement, not part of the product flow; the CLI is scaffolding.
- [ ] **Step 4:** Write `docs/design/zero-to-l3-runs/2026-12-<dd>-wtf-frontend.md` in Task 3's format: every stall, every control below PASS from `final-audit.json` with its reason, each mapped to a gap.
- [ ] **Step 5:** Commit the log.

```bash
git add docs/design/zero-to-l3-runs/
git commit -m "docs: record the first zero-to-L3 run on wtf-frontend" -m "Assisted-by: Claude:claude-opus-5-5"
```

---

### Task 5: Rank the gaps and set the next features

- [ ] **Step 1:** Order the non-deferred gaps by how many controls each unblocks, Level 1 first. Person attestation of manual-only controls stays first unless the run shows something blocking earlier.
- [ ] **Step 2:** For each of the top gaps, draft its feature description for `/speckit.specify` (one paragraph: what, why, the controls it unblocks, the spec sections it changes) and, where it is a bug or small fix, a GitHub issue draft. Save drafts under `/Users/mlieberman/.claude/projects/-Users-mlieberman-Projects-darnit/review-drafts/`. Include the separate ticket from the spec ("Advance acceptance for facts").
- [ ] **Step 3:** Show the ranked list and drafts to the maintainer. Nothing is filed or specified until they approve.
- [ ] **Step 4:** Update `docs/design/zero-to-l3.md` "Deliverables" with the agreed order and commit.

```bash
git add docs/design/zero-to-l3.md
git commit -m "docs: order the zero-to-L3 work from the first run" -m "Assisted-by: Claude:claude-opus-5-5"
```
