# Zero-to-L3 runs

How to run darnit end to end on a fresh copy of a reference project, and how to record what
happened. The design is `docs/design/zero-to-l3.md`.

## Before the first run (once)

- A free GitHub organization for test runs (`$L3_ORG` below).
- Your `gh` login with the scopes the run needs:
  `gh auth refresh -s repo,workflow,read:org,delete_repo`.

There is no second account. Controls that need more than one maintainer are deferred.

## Create a run

From a darnit checkout at the commit you want to run (`uv sync` first):

```
uv run python scripts/l3_run.py create --org $L3_ORG --project wtf-frontend \
    --maintainer @<you> --security-contact <an address that reaches you> --dry-run
```

Check the printed actions, then run it again without `--dry-run`. It creates a public
repository `$L3_ORG/<project>-l3-<timestamp>` from the reference's pre-compliance commit and a
run directory under `~/.local/share/darnit-l3/<name>/`:

| Path | What |
|---|---|
| `repo/` | Clone of the copy; `origin` is the copy |
| `darnit-home/` | darnit's own HOME, with an operator configuration trusting only the copy |
| `plugin/` | darnit's skills from this checkout |
| `mcp.json`, `darnit-gh.sh` | darnit MCP server; the token comes from your `gh` login at launch |
| `darnit-home/.gitconfig` | darnit's pushes authenticate through `gh` and commit as you |
| `start.sh` | Starts Claude Code in `repo/` with only darnit's MCP server |
| `answers.json` | Answers for the copy (not the original project) |
| `run.json` | Org, repository, source commit, darnit commit, time |

## Run it

1. `<run_dir>/start.sh` (add `--model <model>` to pin the model; it spends tokens on your
   Claude login).
2. `/darnit-comply`. When darnit asks which repository, name the copy (`start.sh` prints
   it): darnit sends platform changes to the repository you name, and your token can reach
   the original project too. Answer what is true of the copy; `answers.json` has the values.
3. Approve or decline each preview. Decline platform changes that need more than one
   maintainer, such as required approvals: with one maintainer they block every merge.
4. Merge each pull request darnit opens.
5. Go until the flow ends or cannot go further. Note every place it stalls and what you had
   to do.

## Capture the end state

The local clone is still on the old main or a remediation branch, so first move it to what
GitHub now has, and record the commit in the log header:

```
git -C <run_dir>/repo fetch origin && git -C <run_dir>/repo checkout --detach origin/main
git -C <run_dir>/repo rev-parse HEAD
```

Then audit it:

```
cd <run_dir>/repo && env -u GH_TOKEN -u GITHUB_TOKEN HOME=<run_dir>/darnit-home \
  XDG_CONFIG_HOME=<run_dir>/darnit-home/.config XDG_DATA_HOME=<run_dir>/darnit-home/.local/share \
  XDG_CACHE_HOME=<run_dir>/darnit-home/.cache \
  <run_dir>/darnit-gh.sh audit . --framework openssf-baseline \
  --repo github.com/$L3_ORG/<name> --output json --no-fail > <run_dir>/final-audit.json
```

This audit is a measurement, not part of the product flow.

## The run log

One file per run: `docs/design/zero-to-l3-runs/YYYY-MM-DD-<project>.md`.

Header: run repository, source commit, darnit commit, model, audited commit.

### Stalls

| # | Flow step (1-10, design "The flow") | What happened | What the person had to do | Gap |
|---|---|---|---|---|

### Controls not PASS at the end

| Control | Level | Final status | Why | Gap |
|---|---|---|---|---|

### Gaps

One line each:

`G<n>: <one line> | blocks: <controls> | where: darnit framework / darnit-baseline / skills / run setup | kind: spec change / check / bug / setup | known from spec: yes/no | deferred: yes/no`

Every run log starts with the gaps the design already names:

- G1: A person cannot attest a control that has no step able to conclude PASS (manual-only,
  or FAIL-only checks) | blocks: OSPS-AC-02.01, BR-01.03, BR-03.01, BR-05.01, LE-01.01,
  QA-06.01, BR-01.04, VM-05.03, VM-06.02 and others | where: darnit framework |
  kind: spec change | known from spec: yes | deferred: no
- G2: Confirmations live on the confirmer's machine, not in `.project/` | blocks: every
  confirmed control, for anyone else who audits | where: darnit framework | kind: spec change
  | known from spec: yes | deferred: no
- G3: No advance acceptance of model judgments | blocks: automated runs | where: darnit
  framework | kind: spec change | known from spec: yes | deferred: no
- G4: Found file locations are proposed (`proposed_project_update`) but never recorded |
  blocks: deterministic re-runs | where: darnit framework | kind: spec change | known from
  spec: yes | deferred: no
- G5: Required status checks are asked for before the copy has any pull-request check |
  blocks: OSPS-QA-03.01 | where: darnit-baseline | kind: check | known from spec: yes |
  deferred: no
- G6: Controls that need more than one maintainer (required approvals, OSPS-QA-07.01) |
  blocks: OSPS-QA-07.01 | where: darnit-baseline | kind: setup | known from spec: yes |
  deferred: yes
- G7: Platform changes go to the repository the person names, even when the checkout's origin
  is a different repository (only a warning) | blocks: none directly; a mistyped name changes
  the wrong project | where: darnit framework | kind: bug | known from spec: no (found in
  review of the run setup) | deferred: no
