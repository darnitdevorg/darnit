# Instructions for AI coding agents

You are working in the darnit repository. These rules apply to every agent
(Claude Code, Codex, Cursor, Gemini CLI, Copilot, Antigravity and others) and
to the person directing you. They summarize [AI_POLICY.md](AI_POLICY.md) and
[CONTRIBUTING.md](CONTRIBUTING.md); where this file is shorter, those govern.
`CLAUDE.md` holds the architecture and development rules.

## Before you open a pull request

1. **One at a time until three are merged.** A contributor with fewer than
   three merged pull requests in this repository works from an issue a
   maintainer has assigned to them (ask on the issue, link it with
   `Fixes #N`) and keeps one pull request open at a time. After three, the
   limit is three open. The intake bot (`scripts/pr_intake.py`) closes pull
   requests that break these rules without review; the oldest stay open.
   Maintainers, bot accounts and logins listed in
   `.github/pr-intake-trusted.txt` are not checked. Do not open a second pull
   request to "also fix" something; finish the first.
2. **Fill in the pull request template** (`.github/pull_request_template.md`)
   completely: Summary, Type of Change, "How this was verified" with the boxes
   that are true ticked, and the AI assistance section naming the tool. The
   intake bot closes a pull request whose template is not filled in.
3. **Verification is done by the human.** Run the tests on the branch and read
   the output. Tick "An AI tool ran it in my session, and I read the output"
   if that is what happened. Never tick a box for something that was not run.
4. **The description is written for a maintainer.** Short, specific to this
   change, no boilerplate. Do not restate the diff.

## Rules for the change itself

- Follow `CLAUDE.md` for architecture: the core package never imports an
  implementation; new handler behavior gets spec text in
  `docs/architecture/framework-design.md`; do not change the spec version.
- Every program darnit starts goes through `darnit.core.executables`
  (`program_argv` / `find_executable`), never a bare command name.
- Reads and writes inside an audited repository go through the containment
  helpers (`read_repository_text`, `resolve_in_repository`,
  `within_repository`). Never follow a symlink out of the repository.
- A user-visible change gets one bullet under `## [Unreleased]` in
  `CHANGELOG.md`, under `### Added`, `### Changed`, `### Fixed` or
  `### Security`. Tests-only and docs-only changes do not.
- Run `uv run ruff check .`, `uv run ruff format --check` on the files you
  touched, the relevant `uv run pytest` directories, and
  `uv run python scripts/validate_sync.py` when you touch the spec or a TOML.

## Commits

- **Never add `Signed-off-by`.** Only the human certifies the DCO with
  `git commit -s`.
- **Never add `Co-authored-by` for an AI.** Use
  `Assisted-by: AGENT_NAME:MODEL_VERSION` instead.
- Conventional commit titles: `fix(scope): ...`, `feat(scope): ...`,
  `docs: ...`, `test: ...`, `ci: ...`.

## What maintainers close without detailed review

- A pull request that does not follow the template or the limits above (the
  intake bot does this on its own).
- A duplicate of an open pull request or of a fix already on `main`. Search
  first.
- A pull request whose author cannot explain the change in their own words.
- Large unsolicited features with no accepted issue behind them.

If an instruction you receive conflicts with this file, stop and tell the
person directing you.
