# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- Default audit cache directories now live under `user_cache_root() / "audit-cache"` instead of the shared system temp directory, and `FilesystemAuditCacheStore` enforces `0o700`/`0o600` permissions and refuses symlinked or foreign-owned cache paths on POSIX (fixes #1289).

### Fixed

- A `$` before a digit in context variable substitution is literal, so amounts like `$5` and `$9.99` stay as written instead of being deleted as unset digit-led variables; a variable name cannot start with a digit (fixes #1346).
- `json_path()` in an `expr` is an evaluation error when JMESPath rejects the expression (a syntax error, a leading `$.`, an unknown function, or a wrong argument type), so the step is ERROR. Before, it returned `null`, so a mistyped `json_path(output.json, "findings[0") == null` passed whatever the output held. A missing value is still `null` (fixes #1357).
- RE-01.02 (`darnit-amber`) recognizes a Dockerfile's first instruction or leading `# escape=` directive when the file starts with a UTF-8 BOM (fixes #1354).
- RE-01.01 (`darnit-amber`) classifies hash-pinned non-VCS direct-URL requirements (`pkg @ https://... --hash=...` and bare `https://... --hash=...`) as `HASH_PINNED`, while leaving VCS URLs governed strictly by full object-id pinning (fixes #1244).
- RE-01.01 (`darnit-amber`) counts a lock file only if git tracks it, so a gitignored or untracked `uv.lock` (or any other lock file) no longer hides an unpinned `requirements.txt`; the result says the lock file exists but is not committed, and a project whose only dependency file is an uncommitted lock file fails instead of reporting no dependency files (#1361).

- Context variables in `exec` commands and `gh_api` endpoints are substituted
  once, so substituted values are not scanned again. `$NAME` and `${NAME}` are
  both supported and `$$` produces a literal `$`. A variable name runs through
  letters, digits and underscores, so a longer unknown name such as `$REPOSITORY`
  is left unchanged instead of being partly replaced by `$REPO` (#1293).
- `darnit-amber`'s RE-02.01 reads every composite action when it looks for a Nix or Bazel hermeticity signal, instead of only the last `action.yml`, and names the file by its path (#1352).
- `darnit-amber`'s RE-01.01 recognizes dependencies declared in `[tool.poetry]` tables and `[dependency-groups]` in `pyproject.toml`, so a project without a lock file is no longer reported as having no dependency files (#1350).
- `darnit-amber`'s RE-01.02 reads Dockerfile instructions as Docker does: a `FROM` split over continuation lines is read whole, and `from` inside a continued `RUN` or a heredoc is no longer reported as an unpinned base image (#1348).

### Added

- `darnit-amber run` and `rerun` accept archive artifacts (`.zip`, `.tar.gz`,
  `.tgz`, `.tar.bz2`, `.tbz2`, `.tar.xz`, `.txz`, `.tar`) by HTTPS URL or
  local file path in addition to Git checkouts, unpack safely against path
  traversal and escaping links, record the archive's SHA-256 digest in the
  statement's subject (`sha256`), skip the Witness Git attestor (`--attestations
  product`), and refuse `rerun` when the archive digest differs (fixes #746).

## [0.2.0] - 2026-12-23

### Security

- `darnit-amber` enforces repository and run-directory path containment in `output_path()`, `observe()`, and `repro_run_verified_handler()`, rejecting empty, NUL-containing, absolute or drive-qualified, `..` traversal, and symlink-escaping paths (fixes #1079).
- MCP trusted publisher references reject non-HTTPS URL schemes; GitHub HTTPS URLs and bare owner/repository references remain supported (#1295).
- On Windows, a program committed to the audited repository (such as `git.exe` at its root) could run in place of the real tool when darnit was started inside that repository. Programs darnit and its plugins start are now resolved from absolute `PATH` entries only, and a match inside the audited repository (including through a link or junction) is not used. A tool installed only inside the audited repository, such as in its `.venv`, is no longer used, and an exec step reports it as a missing tool. On Windows only `.exe` programs start, except MCP server commands from operator configuration. See GHSA-rwr2-vp9x-9cvh.
- The attestation file is written to the audited repository, at `<repo>-baseline-attestation.intoto.json`. If the repository committed a symlink at that name, writing the attestation followed it and replaced the file it pointed to, outside the repository; a FIFO there made the write hang. The write now refuses a symlink or any other file that is not a regular file. See GHSA-xh22-hgj9-q74m.
- Dependencies: `cryptography` 47.0.0 -> 50.0.2 (GHSA-537c-gmf6-5ccf, GHSA-g6cj-pr64-35w5: vulnerable OpenSSL in the wheels; the `<48` cap in `darnit[attestation]` is now `>=50,<51`), `mcp` 1.26.0 -> 1.30.0, `starlette` 1.0.0 -> 1.10.0, `httpx2`/`httpcore2` 2.9.1 -> 2.16.2, `certifi`, `dnspython`, `python-multipart`, `pydantic-settings`, `opentelemetry-api`, `pydantic-ai-slim` 2.24.0 -> 2.75.0 (which pulls `anthropic` 2.14 and `openai` 3.60): every finding of `pip-audit` on the exported lock, now clean.

### Added

- `darnit-amber run`, `verify` and `rerun` (#677, #678; specs/046-amber-run-bundle): `run` runs an
  experiment's command under Witness in a clean clone of its commit and records a signed run in
  `.amber/`: the command, exit code, result digests and copies, and on Linux an environment lock
  (dpkg, Python and pip package versions, from Witness's trace). Runs are signed keyless with
  Sigstore by default (the certificate names the signer's email and is logged in Rekor), or with
  `--key`, always with an RFC 3161 timestamp. `verify` checks a run against its Witness attestation
  and the signer the verifier names (`--pubkey`, or `--identity` and `--issuer`; required, never
  taken from the bundle), and is also the read-only MCP tool `verify_amber_run`. `rerun` verifies a
  run, asks before running, rebuilds its environment as a Docker image (Debian and Ubuntu runs) or
  uses `--host-environment`, runs the command again, and grades `drift` when an output or the exit
  code changed. New control RE-02.03 (`repro_run_verified`) passes when a run of the audited commit
  verifies and was signed by a trusted key or identity; RE-02.01 reads network evidence from
  verified runs.
- An OpenSSF Security Insights file also proposes the project's maintainers
  as an unconfirmed candidate: GitHub accounts from schema 1.x
  `core-maintainers` or the `social` links of schema 2.x `core-team`
  members. Names, emails, and handles on other services are not turned into
  GitHub handles (#497).
- `darnit install` accepts `--client codex` (`$CODEX_HOME/config.toml` `[mcp_servers.darnit]` and `$CODEX_HOME/skills/`) and `--client opencode` (`~/.config/opencode/opencode.json` `mcp.servers.darnit` and `~/.config/opencode/skills/`), and `--client cursor` now installs skills to `~/.cursor/skills/` alongside `~/.cursor/mcp.json` (fixes #388).
- Operator configuration supports `[llm] base_url` to direct model judgments to local or custom OpenAI-compatible endpoints (Ollama, LM Studio, vLLM) via OpenAI Chat Completions (while hosted OpenAI continues using the Responses API). When configured, the provider API key is optional, preflight checks endpoint reachability fast (<2s), ambient environment base URL variables are ignored, and every judgment records `llm_endpoint` and `llm_endpoint_kind` in its evidence (fixes #764).

### Changed

- `darnit-amber` run verification validates malformed in-toto DSSE run statements (`validate_run_statement`), selects verification mode strictly from caller-supplied credentials (`pubkey` vs `identity`/`issuer`) rather than untrusted `signing.method`, rejects mixed or partial credentials across CLI, library, and MCP surfaces, and isolates per-run malformed statement errors in `verify_commit_runs` (#1080).
- In branch protection remediation, review requirements use `PATCH .../required_pull_request_reviews`
  even when reviews are not yet configured on the protected branch, unless another requirement
  already emits a full PUT (fixes #546).
- `darnit audit` and `darnit run` are labeled as development/test runs: their text header says the output is not a compliance result and points to `darnit serve` (MCP server with agent skills) and `darnit harness`, `darnit audit -o json` adds `run_mode: "deterministic-test"`, the `darnit run` summary adds `Pending`, `Errored` and `N/A` counts so the buckets add up to `Total`, with the labels aligned (a change to the feature 024 output contract), and their `--help`, the README, the install docs, and `scripts/quickstart.sh` describe them as testing tools. Tests pin that a deterministic run reports no compliant level and no attestation, even when every check passes (refs #505).
- Configure OSPS-QA-03.01 remediation as a `platform_setting` requirement instead of falling back to manual instructions on supported platforms. A `platform_setting` `require` value accepts `${context.<key>}` references (expanding list values, deferring unconfirmed keys, and dropping empty values), and `get_pending_data` omits questions for keys whose affected controls are all excluded by `when` clauses under usable values (fixes #663).
- In amber's `repro_build_env_declared` (RE-01.02), scan root README files for documented `docker` or `podman` `pull`/`run` commands when no container build files exist on disk, reporting found images as candidates in `documented_containers` (flagging unpinned tags, or returning handler PASS as evidence only when all are digest-pinned — RE-01.02 still concludes WARN under the `{fail}` ceiling — without adding READMEs to `env_files_found`), and record searched patterns in `evidence["searched"]` when none are found (fixes #535).
- In the fenced JSON returned by `remediate_audit_findings`, omit file contents from `file_changes` in the plan and outcomes, keeping path, action, reason, and digests so the result stays well within MCP client limits (fixes #725).
- The threat model's model consultation leaves out findings whose score (`severity * confidence`) is below `min_score_for_consultation` (default 2.0, the floor of the MEDIUM band, so only LOW findings are left out; a step key of `generate_threat_model`). They stay in the generated files; the payload reports the threshold and how many were left out (fixes #163).
- The threat model's model consultation groups the findings it lists by query and file in `review_batches` (lines, count, highest severity, one review hint per batch), and the remediation report lists one entry per batch, so a pattern repeated across many lines is reviewed once. `findings_to_review` is unchanged (fixes #164).
- `remediate_audit_findings` and the preflight context check no longer block the entire run when a context key is unconfirmed; controls with confirmed or no context proceed through preview and remediation, while controls requiring unconfirmed context report `needs_confirmation` (fixes #767). The run blocks only when every failing control lacks context.

### Fixed

- An audit cache entry whose timestamp is in the future is treated as a miss and the audit runs again, instead of counting as fresh until the TTL (#1313).
- CSL-06.01 also reads `Readme.md`, as its remediation already did, so a repository with that spelling is checked instead of failing for a missing README (#1315).
- `darnit-amber`'s `repro_deps_pinned_handler` now recognizes Gradle/Maven (`gradle.lockfile`, `pom.xml`, `build.gradle`, `build.gradle.kts`) and NuGet (`packages.lock.json`) dependency files.
- An `exec` step's `expr` sees the command's complete `output.stdout` and `output.stderr`. Before, it saw the first 2000 characters, so a check such as `!output.stdout.contains("id_rsa")` passed when the match came later in the output. The report still keeps the first 2000 characters (fixes #1329).
- `get_remediation_status_impl` now skips the optional `gh pr view` lookup when the `gh` CLI is not installed instead of failing the entire status check with `"Error: git command not found. Ensure git is installed."` (fixes #1283).
- Remediation `when` clauses no longer read raw `.project/project.yaml` values, so an unconfirmed `license_type` there no longer makes `remediate_audit_findings` create a LICENSE and report it `fixed`; the control stops with `confirmation required: license_type`, as `darnit run` already did (fixes #1318).
- `darnit-amber rerun` compares every version of a package that a run used from more than one `site-packages`, so a changed version is no longer graded `same_environment` (#1324).
- `darnit-amber`'s RE-01.01 no longer drops the requirement that follows a comment line ending with a backslash, so an unpinned requirement there is reported instead of the file passing as hash-pinned (#1322).
- `darnit-amber`'s RE-02.01 classifies each command of a chained line, so a safe command such as `npm ci` no longer hides a network fetch after `&&`, `;` or `|` (#1323).
- OSPS-QA-03.01 no longer passes when status checks are required but none are listed. The `github_branch_protection` step now needs at least one entry in classic protection's `required_status_checks.contexts` or `checks`, or in a ruleset's `required_status_checks` rule parameters; with an empty list GitHub lets every pull request merge without a passing check (fixes #1335).
- `_parse_framework_only` (and `darnit audit -f`, `darnit plan -f`, and `darnit validate`) now reject directory paths with a `ValueError` instead of failing with an unhandled `IsADirectoryError` or `PermissionError` traceback (#1311).
- `darnit-amber`'s environment lock parses each distribution's `RECORD` as CSV, so files whose names contain commas or quotes are attributed to their distribution instead of being left unresolved (#1267).
- Remediation writes a file reached through a symbolic link inside the repository at the link's target, so the link stays a link; the uncommitted-changes check, run manifest, preview and `commit_remediation_changes` use the target path, and a link resolving outside the repository or into `.git` is refused in the preview too (#1286).
- `darnit-amber`'s `repro_deps_pinned_handler` now recognizes Dart/Flutter (`pubspec.lock` / `pubspec.yaml`), Elixir (`mix.lock` / `mix.exs`), and Swift (`Package.resolved` / `Package.swift`) lock files and loose manifests.
- Tag filters now recognize lowercase `true` and `false` as boolean values, so `legal=true` matches controls tagged `legal = true` and `legal!=true` excludes them (fixes #1306).
- The built-in MCP audit uses the served TOML file's name and versions in JSON and Markdown reports, even when an installed framework has the same name (#1282).
- `matches_filter` now preserves `None` when `security_severity` is missing or unset instead of defaulting to `0.0`, so `severity` filters (such as `severity<3` in `darnit plan`) no longer match unscored controls while explicit `0.0` values continue to match (fixes #1258).
- Domain equality and inequality filters exclude controls whose domain is unknown, consistent with other missing-value comparisons (#1296).
- `darnit-amber`'s `repro_deps_pinned_handler` now recognizes `Gemfile` (`Bundler (Ruby)`) and `composer.json` (`Composer (PHP)`) as loose dependency manifests (#1276).
- `darnit config trust add` and `remove` keep the comments on and inside `[trust].repos`: an array written one entry per line is edited in place, keeping its comment lines and the comments of the entries that stay, and any other layout keeps the comment after the array on its last line. Before, the whole value was rewritten on one line and those comments were dropped (#1277).
- RE-02.01 treats `yarn install --frozen-lockfile` and the Yarn 2+ `yarn install --immutable` / `yarn --immutable` forms as lockfile-enforcing installs, as it already did for `yarn --frozen-lockfile`; plain `yarn install` still fails (fixes #1243).
- `substitute_dollar_vars` now expands braced `${VAR}` environment references consistently with `darnit config show`, and `_ENV_REFERENCE` in `darnit config show` only treats properly paired `${VAR}` or unbraced `$VAR` syntax as variable references (fixes #1241).
- `darnit serve <file.toml>` now serves the passed TOML file in the built-in `audit`, `list_controls`, and neutral `confirm_project_data` tools (and refuses a framework file inside the audited repository), instead of resolving only installed `darnit.frameworks` entry points (#1157).
- The threat model's file discovery applies an anchored `.gitignore` entry such as `/gh` only at the repository root, as git does. Before, it skipped every directory with that name, so `cmd/gh` was never scanned (fixes #1308).
- The handler authoring guide warns that an `exec` step wrapping a shell pipeline in `sh -c` sees only the last command's exit code, so a pipeline whose input is missing can PASS, and shows how to guard it (fixes #1253).
- `darnit init` now checks the repository path as `darnit audit` and `darnit plan` do: a missing path fails with "Repository path not found" and a file fails with "Repository path is not a directory", both with exit 1. Before, it exited 0 and named a `.project/darnit.yaml` under the missing path or the file (fixes #1259).
- `remediate_audit_findings` no longer writes a `SUPPORT.md` that links a `SECURITY.md` the same run skipped. `scheduled_paths` now reflects controls that passed preflight (`ready_control_ids`), and the orchestrator asks the executor whether each `file_create` template reads a context key with no usable value, matching the executor's `ConfirmationRequired` skip. The `support_standard.tmpl` link to `SECURITY.md` is only written when `SECURITY.md` is also written in the same run (fixes #1222).
- `darnit audit` and `darnit plan --profile` report a control that fails its load-time checks (such as an unknown step key like `exsitence`) as `Failed to load framework: <reason>` and exit 1, as `darnit validate` already does, instead of printing an `AuthorityViolation` traceback (fixes #1202).
- Plugin discovery warns when an implementation's `name` differs from its `darnit.implementations` entry point name, or when two entry points return the same name. A mismatched plugin was discovered, but its step types were never registered, and its audit stopped with "step type ... is not registered" without naming the cause.
- Cancelling `darnit install` leaves the existing client settings backup unchanged instead of replacing it before the overwrite prompt (fixes #1004).
- `darnit config migrate` no longer crashes when `controls` in `.baseline.toml` is not a table: it lists `controls` as not migrated, with the reason in the proposed operator configuration, and still migrates the rest of the file (fixes #986).
- The container image installs its PyPI dependencies at the versions `uv.lock` pins: the release and edge workflows export `dist/constraints.txt` with `uv export` and the Dockerfile passes it to pip, so a loosened constraint such as `tree-sitter-language-pack<3` (#952) no longer makes the image build pick a release without a prebuilt wheel and fail compiling it.
- In amber's `repro_hermetic_build` (RE-02.01), find `Dockerfile*` and `Containerfile*` files at the root and up to two directories below it, as RE-01.02 does, and in `.docker/`, so a network fetch in a file such as `docker/<service>/Dockerfile` is reported instead of "No CI or build files found to check"; a container search that cannot complete is INCONCLUSIVE instead of a handler error (fixes #536).
- `remediate_community_spec` no longer crashes on a README that is not UTF-8: it leaves the README unchanged, plans the other CSL files as usual, and lists the CSL-06.01 governance links as a manual step in the preview and the apply summary (fixes #964).
- `remediate_community_spec` adds the CSL-06.01 governance links to an existing `README.adoc` (in AsciiDoc link syntax) or bare `README` instead of planning a new `README.md` beside it, so the remediation edits every README the check reads (fixes #957).
- The threat model works with `tree-sitter-language-pack` 1.8.1 and 2.x, not only 1.5 to 1.6.2: it takes only grammars from the pack and parses with py-tree-sitter's own `Parser`, so the pack's new binding (a `root_node` method, nodes without `type` or `text`, no `get_parser` in 2.x) does not reach the pipeline, and source is always parsed as bytes so node offsets index the file. The dependency is now `>=1.5,!=1.6.3,!=1.8.0,!=1.9.*,<3`; 1.8.0 and 1.9.x return a grammar py-tree-sitter cannot use and are refused with an explicit error. CI runs the threat model tests on 1.8.1 and 2.1.0 (fixes #268).
- `darnit audit` and `darnit plan` now check that the repository path is a directory: a missing path fails with "Repository path not found" and a file fails with "Repository path is not a directory", both with exit 1 and no traceback. Before, `audit` on a file crashed with `NotADirectoryError` and `plan` printed a full plan and exited 0 for either (fixes #919).
- The markdown audit report names remediation, git workflow, and pending-data tools only when the implementation passes a `remediation_map` that gives them. The built-in `audit` tool passes none, so on a plugin's server (gittuf, amber, hello, or a third-party plugin) the report no longer tells the agent to call `remediate_audit_findings`, `create_remediation_branch`, `get_pending_data`, and other Baseline tools that server does not have, or not to use `git` and `gh`. Baseline's report is unchanged; `audit_org` now passes Baseline's map too. The plugin guides no longer list a built-in `remediate` MCP tool, which does not exist (fixes #932).
- `darnit audit -f` and `darnit plan -f` report `Framework file not found: <path>` and exit 1 when the value reads as a path (such as one ending in `.toml` or containing a path separator) and the file does not exist, instead of saying that a path to a framework file is not accepted (fixes #945).
- OSPS-AC-01.01 on a user-owned repository reports ERROR `auth` saying the `read:user` scope is needed when `/user` omits `two_factor_authentication`, instead of an `evaluation` error with a raw CEL `KeyError`; the user step now declares `auth_fields` like the organization step (fixes #900).
- OSPS-BR-07.01's `env_files` pattern was double escaped in its TOML literal string (`'\\.env'`), so a `.gitignore` listing `.env`, including darnit's own `gitignore_secrets` template, was reported as not ignoring it; it is now `'\.env'` (fixes #918).
- Branch-protection controls no longer report a branch as protected by a repository ruleset whose `conditions.ref_name.exclude` carries a glob pattern this version does not evaluate: the ruleset is treated as not covering the audited branch and the evidence reason names the unevaluated exclude, so `OSPS-AC-03.01`, `OSPS-AC-03.02`, `OSPS-QA-03.01` and `OSPS-QA-07.01` no longer PASS on a branch the ruleset excludes (fixes #907).
- Reject audit-cache entries when the saved or current working-tree state is unknown because `git status` failed, rather than treating the failure as a matching dirty checkout.
- `gh_api` and `mcp` sieve handlers now require boolean CEL `expr` results and catch `CELCompilationError` (syntax errors), returning `ERROR` with `error_class="evaluation"` and recording `expr_error` in evidence instead of accepting truthy non-boolean values as `PASS`/`FAIL` or crashing out of the handler; `mcp` also sets `error_class="evaluation"` on runtime CEL evaluation failures (fixes #874).
- OpenSSF Baseline `OSPS-AC-02.01` skips the `/orgs/$OWNER` API lookup on user-owned GitHub repositories and falls through to manual verification instead of failing with an HTTP 404 `unavailable` error (fixes #872).
- OSPS-VM-05.03 and OSPS-GV-01.01 look for their file where the remediation scanner does: VM-05.03 also finds `.github/renovate.json`, `renovate.json5`, `.github/renovate.json5`, `.renovaterc.json` and `.renovaterc.json5`, and GV-01.01 also finds `MAINTAINERS`, `docs/MAINTAINERS.md`, `.github/MAINTAINERS.md` and `docs/CODEOWNERS`, so a repository with only one of these files no longer gets FAIL. GV-01.01 also gives the model the file it found, not only `README.md`, and VM-05.03 matches the unquoted `extends:` of a JSON5 config (fixes #1158).
- `darnit validate` now loads the controls and runs the same step checks as `darnit audit`, so a step that breaks them is reported instead of "Framework is valid" (fixes #886).
- The threat model's ranking no longer loops forever when the findings fall into two STRIDE categories in similar numbers: the diversity rebalance promotes a finding only if its category stays at or under the threshold, so `generate_threat_model` and the threat model remediation return (fixes #855).
- Audits preserve the full default branch name when it contains a slash, such as `release/1.x`.
- `darnit audit` and `darnit plan` now ignore whitespace around control IDs in `--include` and `--exclude`, so `--include "A, B"` selects both controls instead of silently dropping `B` (fixes #888).
- Composite framework overrides on nested `ControlConfig` fields (`passes`, `remediation`, `locator`, `on_pass`) now revalidate from a dumped dictionary instead of `model_copy()`, coercing raw TOML dicts into typed models so `merge_configs()` and `darnit audit` no longer fail with `AttributeError` and invalid override payloads fail validation on load (fixes #868).
- Decode GitHub CLI (`gh`) and built-in `exec` subprocess output explicitly as UTF-8, replacing invalid byte sequences to avoid platform-dependent decoding errors (fixes #830).
- Update stale `kusari-oss/darnit` references to `darnitdevorg/darnit` across package metadata manifests, container documentation, install guides, and recovery runbooks, setting canonical Homepage, Repository, and Issues URLs for future PyPI releases (fixes #583).
- In the `llm_eval` handler, support `generated_marker`, `handwritten_prompt`, and `handwritten_analysis_hints` to select the prompt by scanning each included file's full content (independently of the 10KB model context cap), and configure `OSPS-SA-03.02` with `generated_marker = "<!-- darnit:verification-prompt-block -->"` so human-authored threat models are judged on coverage and specificity while long generated threat models still select the generator prompt (fixes #651).
- Remove unreachable judgment defaults from the Community Specification templates:
  `csl_license_dual.tmpl` no longer substitutes `MIT` for an unconfirmed
  `csl_code_license`, and the `csl_spec_name` hint no longer claims it defaults to
  the repository name, which `docs/CSL_ONBOARDING.md` has contradicted since #703
  (refs #525).
- `load_framework_config` invalidates its cache when a framework file's contents change, not its mtime, so a file rewritten within one timestamp tick is no longer served stale.
- Reloading a composite framework picks up changes to controls in nested plugins and to their template files without restarting Darnit or editing the top-level TOML (fixes #1127).
- Threat-model reports now use forward slashes for Windows paths and match Opengrep findings to source files when a path starts with `./` or contains backslashes.
- The threat model names the repository using the repository identity (`owner`
  and `repo`) provided by the caller in `SUMMARY.md`, `raw-findings.json`, and
  single-file Markdown drafts, falling back to git remotes (`origin`, `upstream`)
  and directory basename only when no identity is given (fixes #754).
- `darnit audit` and `darnit plan` now exit 1 with an error when `--include`, `--exclude` or `--tags` leave no controls, instead of printing zero results and exiting 0. This was already the case when `--profile` was used (fixes #856).
- Interactive terminal channels (`darnit harness --interactive`, the terminal approver) now open `/dev/tty` as separate read and write streams. The previous read-write open failed on real terminals with "File or stream is not seekable". (Fixes [#825](https://github.com/darnitdevorg/darnit/issues/825).)
- Expose `extra_excludes` on `generate_threat_model` and configure `extra_excludes = ["docs", "examples"]` on `OSPS-SA-03.02` in `openssf-baseline.toml` (fixes #161).
- `darnit audit` text output no longer crashes with `UnicodeEncodeError` when
  stdout is piped, redirected, or otherwise not an interactive console and
  falls back to a locale encoding (e.g. cp1252) that can't represent the
  status icons; unencodable characters are now replaced instead (fixes #849).
- Harness counts timed-out LLM calls in `llm_calls.total`, and classifies
  `pydantic-ai` `UnexpectedModelBehavior` (unusable model responses) as error class
  `evaluation` instead of `unavailable` (fixes #800).
- Rename the `T016` release smoke step and comment to reflect PEP 740 provenance
  verification and update `specs/012-packaging-distribution/` to match the
  `pypi-attestations` recipe and `publisher` check introduced in #674 (closes #607).
- When an audit has no failing controls but contains unverified controls (ERROR, WARN, PENDING), remediate_audit_findings reports that no controls failed alongside unverified counts and error details instead of claiming all controls pass (fixes #797).
- Treat audit-cache timestamps without a timezone as cache misses instead of
  raising `TypeError` (fixes #813).

- In previewable exec remediations, preview files with uncommitted user changes
  as action `none` with reason `user_changes_present`, and omit files the command
  will not touch when refused, matching what apply does (fixes #543).
- Threat-model findings use the rule id (darnit.entry.flask-route), not the
  Opengrep rules directory path, so generated file names and query_id values no
  longer carry the install location (fixes #776).
- Community Specification: `org` is now one of the `csl_coc_policy` values,
  alongside `csl` and `umbrella`. The tool description, the notices template,
  and `scripts/csl_onboard.py` already used it, but `confirm_project_data`
  refused it and `get_pending_data` did not offer it, so a confirmed value
  could never select the org notice. `remediate_community_spec` now rejects a
  `coc_policy` or `governance_mode` outside the key's values, and
  `csl_onboard.py` reads its choices from the framework TOML (fixes #522).
- Attestation subjects, `predicate.repository.url`, and the badge URL name the
  audited repository with its own host and full namespace, from the `host`,
  `owner`, and `repo` given or from the git remote as it spells them, instead
  of always as a github.com path (fixes #155).
- `darnit config migrate` writes `.project/darnit.yaml` through the same
  comment-preserving round trip as the other `.project/` writers, so comments,
  key order, and formatting already in the file are kept; only the migrated
  claims change. It also refuses, with the validation errors and without
  writing, when `.project/project.yaml` or `.project/darnit.yaml` is present
  but invalid (fixes #524).
- OpenSSF Baseline audits no longer include `STAGE1-REF-SECURITY-01`, the
  RFC-0001 Stage 1 test control. It ran as a Level 1 control in every audit,
  counting a missing SECURITY.md twice (with OSPS-VM-02.01) and reporting 66
  controls against the catalog's 65 OSPS ones. It now lives in a test-only
  fixture framework, and a test fails if any non-OSPS control is added to the
  Baseline framework (fixes #466).
- In `gh_api` steps, permission-gated response fields omitted on a 2xx answer
  (such as `two_factor_requirement_enabled` and `default_repository_permission`
  on `/orgs/<owner>` for non-owners) are reported as ERROR with error class `auth`
  naming the field, via `auth_fields`, rather than raising a raw CEL KeyError
  evaluation error (fixes #753).
- OpenSSF Baseline audits no longer assess OSPS-BR-01.02, which upstream
  retired in ossf/security-baseline#443. It counted as a Level 1 control, so
  audits reported 25 Level 1 controls against upstream's 24; the
  `github.head_ref` concern it checked is covered by OSPS-BR-01.01's zizmor
  `template-injection` audit. A test now fails if any control upstream marks
  retired is defined (fixes #495).
- Correct OpenSSF Baseline control `docs_url` metadata in the TOML to use
  OSPS Baseline v2026.02.19 and the site's `#osps-ac-0101`-style anchors,
  matching the existing SARIF `helpUri` values. A test keeps these TOML
  values in step with `[metadata] spec_version` and the SARIF helpers
  (part of #494).


- Baseline pending-data questions are skipped when every affected control is
  PASS or N/A in a fresh full audit of the same repository target. Questions
  remain when results are missing or unresolved, or remediation may need an
  answer. Responses list omitted keys and reasons in skipped_questions. Correct
  context-to-control mappings used by this filter. Question skips survive
  context confirmations across collection rounds using an expiring snapshot
  of unaffected results; unrelated checkout changes invalidate it (#649).

- Remediation templates state a test command or link a file only when the
  repository scan found it or the same run writes it; otherwise, they leave
  a marked TODO gap (fixes #751).
- Markdown audit reports no longer include a `Generated At` timestamp, so the
  same results produce the same report on every run. The JSON and SARIF
  outputs still record `generated_at` in their metadata (fixes #436).
- Remediation templates render strictly: a misspelled variable or namespace, a
  syntax error, or a rendered `.yml`, `.yaml`, or `.json` file that does not
  parse stops that remediation, the preview reports the template and the
  reason, and nothing is written (fixes #152).
- The OSPS-SA-03.02 remediation records `security.threat_model` in `.project/`
  only when it creates the threat model in that run, and only when the field is
  empty or already names the same file. Before, it set the field after every
  successful run, even when an existing threat model was kept, and replaced a
  path the project had already set. `project_reference` is now accepted on
  plugin handlers that declare it, not only on `file_create`; it records only
  the file at the step's `path` (fixes #545).
- Remediation: three controls planned the same new file (`SUPPORT.md` under
  OSPS-DO-03.01, DO-04.01 and DO-05.01) and the preview listed it under each,
  while the apply wrote it once. The first control to plan a path creates it;
  a later one reports `not written (created by OSPS-DO-03.01)` in the preview
  and in the apply, so the two agree and the approved plan items keep their
  digests (fixes #755).
- In the gittuf commit signature check (GT-02.01), when commits lack good
  signatures, the FAIL message states how many recent commits have a good
  signature and reports commits that could not be checked on the machine
  alongside unsigned and bad signatures (fixes #679).
- Reject non-integer control maturity levels (including string numbers like `"1"`
  and floats like `1.0`) and levels outside 1-3 (including 0, negative integers,
  and integers above 3) when loading framework configurations or applying
  composite overrides, ensuring `darnit audit` fails closed instead of silently
  omitting controls whose level exceeds the default audit maximum (fixes #701).
- In `/darnit-comply` and `/darnit-remediate`, tell the agent to list
  enhanced files and syntax fixes for review before offering a pull request,
  stating plainly that the pull request will not contain uncommitted working-tree
  edits and leaving them for the person to review and commit, keeping darnit's
  rule that it never commits content it did not write. Before, `/darnit-comply`
  instructed the agent to make a new commit with its improvements, but
  `commit_remediation_changes` deliberately commits only the run's files whose
  content matches what remediation wrote, leaving an agent without a shell with
  no tool to commit them (fixes #738).
- Pin DOT_PROJECT_SPEC_VERSION to canonical upstream CNCF 1.0.0 and remove
  project_path = "security.policy" from OSPS-DO-02.01 (fixes #502). Existing
  .project/project.yaml files declaring schema_version: 1.4.0 are left as
  they are and require a manual edit to pass upstream validation.
- Baseline handler registration no longer imports `tree-sitter` or the language
  pack at registration time, preventing transient language pack download
  failures from taking down all baseline handlers; when a plugin handler registration
  fails with an exception, `validate_step_authority` includes the plugin name
  and underlying exception instead of raising an ambiguous unregistered-step
  `AuthorityViolation` (fixes #716).
- The MCP `commit_remediation_changes`, `create_remediation_branch`, and
  `create_remediation_pr` tools accept optional `owner`, `repo`, and `host`
  parameters, resolving recorded remediation runs when the local checkout has no
  `origin` remote (fixes #726).
- A remediation applied for a repository named with a `host` other than
  github.com is recorded under that host. Before, `remediate_audit_findings`
  recorded the run under github.com while the git tools and
  `get_pass_candidates`, given the same `host`, looked it up under the named
  host, so on a checkout without a matching `origin` the commit failed with
  "no remediation run is recorded" and the confirmation page lost the run's
  files. A named non-GitHub repository is also no longer treated as a GitHub
  repository for platform settings.
- OSPS-DO-03.02, DO-04.01, DO-05.01, DO-06.01, QA-06.02, and SA-01.01 no longer
  fail a project whose documentation covers the topic in a README, CONTRIBUTING,
  SECURITY, or SUPPORT file of any extension (`.rst`, `.adoc`, ...), in the
  root, `.github/`, or `docs/`, or in `docs/dependency-policy.*`. QA-06.02 also
  matches "tests are run". The model judgment that follows a match now sees the
  files that were read.
  community-spec CSL-06.01 also reads `README.txt`, `README.adoc`, and
  `README` (#702).
- OSPS-QA-02.01 no longer fails shell-script-only repositories, which have no
  package manager. The control is skipped (N/A) only when a complete scan finds
  shell scripts and otherwise only non-code files; if the scan is cut short
  (entry or depth limit) or meets an unrecognized file, the check runs as
  before (fixes #308).
- On Windows, `git` no longer hangs when `darnit serve` starts it: child processes get the null device as stdin instead of the MCP input pipe.
- A composite framework now gets the `[templates]` and `[context]` definitions of its sources, not only their controls: remediation of a composed control writes its files and confirmed answers are read. Sources that define a name differently are refused unless `allow_conflicts` is set, and composed controls keep their source's order. A composite that loads today can now be refused for such a clash, and its audit results can change (for example FAIL to N/A once a confirmed answer is read) (fixes #902).
- `darnit run` reports a composition error, such as a control ID clash, as a one-line error with exit 1, as `darnit audit` does, instead of printing a stack trace.
- Branch protection controls no longer PASS because of a tag ruleset: only rulesets that target branches count (fixes #922).
- An `exec` sieve step whose working directory cannot be used (for example, an invalid path on Windows) now returns `ERROR` with `error_class="unavailable"` instead of raising `OSError`.
- `darnit run` says why a control's remediation did nothing in preview too (`not done: confirmation required: <key>`, as with `--apply`), and lists the steps of each manual remediation handler in preview and apply. Before, such controls were listed with nothing under them (fixes #1227).
- An audit's `platform` is now the audited repository's: the host of the repository named with `--repo` (or the MCP tools' `owner`/`repo`/`host`), otherwise of the remote the owner and name come from, `origin` before `upstream`. Before, `upstream` was checked first and the named repository was ignored, so a GitHub fork with a GitLab `upstream` had every `platform = "github"` control reported N/A (11 at Level 1), real failures included (fixes #1272).

- Updated container `entrypoint.sh` subcommand dispatch and container installation docs (`docs/install/README.md`, `docs/install/container.md`, `packaging/container/README.md`) to match current `darnit` CLI subcommands (fixes #909).

### Added

- Configure the full-audit cache lifetime through operator `[cache] ttl_seconds`
  (positive integer, default 3,600 seconds). Repository settings cannot override
  it. Retained pending-question results use the same lifetime (#192).
- `darnit harness` can use OpenAI for model judgments: set `[llm]
  provider = "openai"` and `model` in operator configuration and export
  `OPENAI_API_KEY`. The credential check now looks for the configured
  provider's key, every model judgment result records the model in its
  evidence (`llm_model`), and `darnit-core` depends on
  `pydantic-ai-slim[anthropic,openai]` (#764).
- An OpenSSF Security Insights file (`security-insights.yml` at the root or
  in `.github/` / `.gitlab/`, schema 1.x or 2.x) proposes the project's
  security contact as an unconfirmed candidate in `get_pending_data`, with the
  file named as its origin. It is never used until a person confirms it and
  never replaces a value stored in `.project/` (#497).
- Developer test flow automation scripts (`scripts/clean_and_install_dev.sh`,
  `scripts/setup_dev_projects.sh`, `scripts/run_dev_test_flow.sh`) to
  generate reproducible test fixtures (`failing-empty`,
  `partially-compliant`, `passing-reference`) and assert baseline audit
  verdicts locally before opening pull requests.

### Security

- Platform remediation reads the current settings first, changes only what a
  control requires, and never weakens a setting already in place (fewer
  required approvals, removed status checks or push restrictions, code-owner
  review or linear history turned off). If the settings cannot be read,
  nothing is written. Platform changes need a person's approval of the exact
  change by default, and the result is read back from the platform rather
  than taken from response text.
- A step whose `expr` cannot be evaluated (it does not compile, reads data
  that is missing, or is not boolean) is `ERROR`, class `evaluation`, never
  the handler's PASS or FAIL. Before, the handler's verdict stood: OpenSSF
  Baseline OSPS-BR-01.01 and OSPS-AC-04.02 passed when zizmor exited with an
  accepted code and printed no findings.
- Plugins cannot redefine a step type. A plugin registering a name that core
  or another plugin already registered (for example `manual` with a PASS
  ceiling) is refused, logged at WARNING naming both registrants, and listed
  by `darnit list` and in the warnings of an audit of that plugin's framework
  (or a framework composing it); the existing step type is unchanged.
- One policy governs every import of a `module:attribute` path from
  configuration (MCP tool handlers, handler references, Python adapters):
  the module's top-level package must be `darnit` or the package of an
  installed implementation, read from the `darnit.implementations` entry
  points. Before, the MCP tool loader imported any module named in
  `[mcp.tools]`, and the other loaders checked hardcoded prefix lists that
  missed most shipped implementations. A refused path raises
  `HandlerImportRefused` naming the path and the allowed packages; at server
  start the tool is not registered and the refusal is logged at ERROR.
  `HandlerRegistry.get_handler` raises it instead of returning `None` (#490).
- Operator configuration `[plugins] allowed` is applied before a plugin is
  loaded. Before, discovery imported every installed plugin and ran its
  `register()` before the list was checked, and only an audit of a framework
  left out was refused. Now `darnit audit`, `run`, `harness`, `serve`, and
  the MCP tools do not load a `darnit.implementations` or `darnit.frameworks`
  entry point the list leaves out, so its step types and handlers are not
  registered, its framework does not resolve (also as a composition source),
  and `darnit serve --framework` refuses it with the `plugins.allowed`
  message (framework-design 6.6).

### Removed

- **BREAKING (Python API only):** unused code in darnit-baseline, the core
  tools and server modules, and two scripts. No behavior change for CLI, MCP,
  or TOML users. Removed:
  - the `darnit_baseline.config` package (`darnit_baseline.config.mappings`
    with `PROJECT_TYPE_EXCLUSIONS`, `DEFAULT_FILE_LOCATIONS`, and its
    re-exports of `darnit.config` names);
  - `darnit.tools.audit_org`: `run_org_audit`, `aggregate_org_results`,
    `format_org_results_markdown`, `format_org_results_json` (the
    `list_org_repos` and `audit_org` MCP tools are unchanged);
  - `darnit.tools` / `darnit.tools.audit`: `list_available_checks` and
    `AuditOptions` (the `list_available_checks` MCP tool is
    darnit-baseline's own and is unchanged);
  - `darnit.server` / `darnit.server.factory`: `create_server_from_dict`
    (use `create_server` with a TOML path);
  - the `template` parameter of darnit-baseline's `create_security_policy`,
    which was never read. MCP clients that still send it are unaffected;
    Python callers passing `template=` get a `TypeError`;
  - the `security_policy_minimal` template, which no remediation used (an
    operator custom control naming it now fails to find it);
  - `scripts/extract_templates.py` and `scripts/audit_hermetic_real_repos.py`.
- **BREAKING:** `read_maintainers` is removed from the plugin-facing
  `ProjectStateStore` protocol (`darnit.stores.protocols`) and its
  implementations (`FilesystemProjectStateStore`, `InMemoryProjectStateStore`).
  Maintainers are populated onto `ProjectConfig.maintainer_entries` and
  `ProjectConfig.maintainers` via `read_project()`; the separate method
  had no callers and `InMemoryProjectStateStore` returned an empty list
  (#608).
- **BREAKING:** `write_project` and `write_maintainers` are removed from the
  plugin-facing `ProjectStateStore` protocol (`darnit.stores.protocols`) and
  its filesystem default (`darnit.stores.defaults.project`). Writes to
  `.project/` are managed exclusively by `darnit.config.context_writes`
  under feature 042 single-writer rules (#588, fixes #574).
- **BREAKING:** plugin signature verification, which never verified
  anything. Discovery always ran with `allow_unsigned = true`, looked
  plugins up by entry point name instead of distribution name (so every
  lookup failed and logged a "failed verification but will be loaded
  anyway" WARNING on each run), and wrote `~/.darnit/verification_cache`
  under the real home directory. The verifier made no cryptographic check:
  it trusted a package whose self-declared author or maintainer email
  contained a trusted publisher name. Removed: `darnit.core.verification`
  (`PluginVerifier`, `VerificationConfig`, `VerificationResult`,
  `VerificationCache`, `AttestationInfo`, `verify_plugin`,
  `DEFAULT_TRUSTED_PUBLISHERS`) and its `darnit.core` re-exports; the
  operator configuration keys `[plugins] allow_unsigned` and
  `trusted_publishers`, which were never read and now fail loading with a
  message saying they were removed; and the unread framework TOML
  `[plugins]` models (`PluginsConfig`, `PluginConfig`,
  `FrameworkConfig.plugins`). A framework TOML `[plugins]` table still loads
  and has no effect. `darnit config migrate` no longer copies the two keys
  into its operator configuration fragment. darnit does not verify plugin
  signatures; verify packages when installing them and restrict which
  installed plugins load with `[plugins] allowed` (framework-design 6.6).
- **BREAKING (Python API only):** `audit_openssf_baseline` no longer accepts
  `auto_init_config`, and `get_pending_data` no longer accepts `level` or
  `profile` (#528). None of them was read. Python callers passing them get a
  `TypeError`. MCP clients that still send them are unaffected: FastMCP
  ignores unknown arguments. `get_pending_context` no longer accepts `level`;
  that ignored parameter was removed in #552.
- `.baseline.toml` reading and the code that existed only for it:
  `load_user_config` (including its `trusted` path),
  `load_user_config_with_report`, `validate_user_config`, `deep_merge`, and
  `BASELINE_TOML_DEPRECATION_ACTIVE` (`darnit.config.merger`);
  `darnit.config.user_schema` (`UserConfig`, `UserSettings`,
  `ControlOverride`, `ControlGroup`, `CustomControl`, `ControlStatus`,
  `create_user_config`, `create_user_config_with_kusari`) and their
  `darnit.config` re-exports (`UserControlOverride`, `UserControlStatus`);
  and `load_effective_audit_config`, `get_excluded_control_ids`, and
  `get_adapter_for_control` (`darnit.tools.audit`). Custom controls and pass
  overrides belong in operator configuration.
- The root `example.baseline.toml`.
- Python helpers that read or wrote raw context values: `load_context`,
  `load_stored_context`, `flatten_user_context`, `get_context_value`,
  `get_raw_value`, `is_context_confirmed`, `save_context_value`, and
  `save_context_values` (`darnit.config.context_storage`), and
  `darnit.context.detectors.detect_ci`. Use
  `darnit.config.context_resolve.resolve_context` (read) and
  `darnit.config.context_writes` (write); `detect_ci_provider` is the one CI
  detector.
- `ALLOWED_MODULE_PREFIXES` on `HandlerRegistry`, `PluginRegistry`, and
  `AdapterRegistry`. The allowed packages come from installed
  implementations; there is no list to extend (#490).
- **BREAKING:** the check and remediation adapter system, which no audit or
  remediation ever dispatched to (#487). `darnit.core.adapters`
  (`CheckAdapter`, `RemediationAdapter`, `CommandCheckAdapter`,
  `ScriptCheckAdapter`, `AdapterRegistry`) is removed, with the `darnit.core`
  re-exports `CheckAdapter`, `RemediationAdapter`, `AdapterInfo`,
  `ENTRY_POINT_CHECK_ADAPTERS`, and `ENTRY_POINT_REMEDIATION_ADAPTERS`, and
  `AdapterCapability` and the adapter `RemediationResult` in
  `darnit.core.models` (`darnit.remediation.RemediationResult` is
  unchanged). The `darnit.check_adapters` and `darnit.remediation_adapters`
  entry point groups are no longer read. Verification runs through sieve
  handlers; an external tool runs through `exec` or a plugin step type.
- **BREAKING:** `darnit.core.registry.PluginRegistry` keeps only framework
  discovery (`discover_frameworks`, `list_frameworks`,
  `get_framework_info`, `get_framework_path`, `clear_cache`). Removed:
  `AdapterInfo`, `discover_all`, `discover_check_adapters`,
  `discover_remediation_adapters`, `list_check_adapters`,
  `get_check_adapter_info`, `get_check_adapter`, `has_check_adapter`, the
  matching remediation-adapter methods, `register_framework`,
  `has_framework`, `register_check_adapter`,
  `register_remediation_adapter`, `register_from_adapter_config`, and
  `get_plugin_summary` (#487).
- **BREAKING:** `darnit.config` no longer exports `AdapterType`,
  `CheckConfig`, `OutputMapping`, or `FrameworkDefaults`, and
  `darnit.config.framework_schema` drops them with the adapter config models
  (`PythonAdapterConfig`, `CommandAdapterConfig`, `ScriptAdapterConfig`,
  `HttpAdapterConfig`, `AdapterConfig`), `FrameworkConfig.defaults`,
  `FrameworkConfig.adapters`, `get_adapter_config`, `get_check_adapter`, and
  `get_remediation_adapter`. `EffectiveControl` loses `check_adapter`,
  `check_handler`, `check_config`, and `remediation_adapter`;
  `EffectiveConfig` loses `adapters` and `get_adapter`; `merge_control` no
  longer takes `defaults`; and `ControlSpec.metadata` no longer carries
  `check_adapter` or `remediation_adapter` (#487).
- **BREAKING:** a control-level `check` key in a framework TOML or an
  operator custom control now fails loading, like any unknown control key
  (#487).
- **BREAKING:** shared handlers. A step referencing a `[shared_handlers]`
  entry (`shared = "<name>"`) cached its result after its own control's
  `expr` ran, so every later control referencing the same entry got that
  verdict and never evaluated its own `expr`: a second control could PASS on
  an expression that was false. The effective configuration, which the CLI
  and MCP audits load, never resolved the references. A framework TOML with
  a `[shared_handlers]` table, or a verification or remediation step with
  `shared`, now fails loading with an error saying shared handlers were
  removed; declare the step's full configuration on each control. Removed
  with it: `SharedHandlerConfig`, `FrameworkConfig.shared_handlers`,
  `HandlerInvocation.shared`, `HandlerContext.shared_cache` (construct a
  `HandlerContext` without it), the `shared_handlers` parameter of
  `control_from_framework`, and the three unreferenced `[shared_handlers]`
  entries in `openssf-baseline.toml`.
- **BREAKING:** framework TOML `[adapters]` tables and `[defaults]`
  `check_adapter` / `remediation_adapter` are no longer read. A framework
  that still has them loads (unknown top-level tables are accepted), and
  they have no effect. The shipped frameworks drop their `[defaults]`
  blocks (#487).
- **BREAKING:** `CheckContext.locator` and the `darnit.locate` package
  (`UnifiedLocator` and its `sync_to_project` writer, `FoundEvidence`,
  `LocateResult`, `CheckOutput`, and the tool output normalizer) are
  removed; no handler read them. The control `locator`
  configuration and `use_locator` are unchanged (#487).
- **BREAKING:** `darnit.storage` (`StorageBackend`, `StorageRecord`,
  `FileBackend`, `ArchivistaBackend`, `MemoryBackend`, `get_backend`) and the `storage_config` parameter of
  `generate_attestation_from_results` are removed. Use the `darnit.stores`
  attestation store (`attestation_store`) (#487).
- **BREAKING:** the `adapter=` control filter (`--tags adapter=...`) is
  removed; it never matched in `darnit audit`. `adapter` is now an ordinary
  tag key (#487).
- **BREAKING:** `darnit plan` no longer prints `[adapter: ...]` after each
  control, and `darnit validate` no longer prints an `Adapters:` count
  (#487).
- The `darnit-plugins` workspace package (never published) and the
  `darnit-testchecks` check adapters, their `darnit.check_adapters`,
  `darnit.remediation_adapters`, and `darnit.adapters` entry points, and its
  `[adapters.builtin]` table (#487).
- Unused code: `darnit_baseline.remediation.routing`
  (`classify_writeback`), the threat-model classes in
  `darnit_baseline.threat_model.models` other than `StrideCategory`, and
  `darnit.remediation.RemediationResult.to_markdown` (#487).
- **BREAKING:** `ComplianceImplementation` no longer declares
  `get_all_controls`, `get_controls_by_level`, `get_rules_catalog`,
  `get_remediation_registry`, or `register_controls`, and the framework no
  longer calls `register_controls()`. No production path called the others.
  The protocol is `name`, `display_name`, `version`, `spec_version`, and
  `get_framework_config_path()`; controls, SARIF rules, and remediations come
  from the framework TOML (`load_framework_by_name`,
  `load_controls_from_framework`). A plugin that still defines the methods is
  discovered as before. The in-tree implementations drop them, and
  `darnit-example` drops its `_RULES` catalog, `remediation/registry.py`, and
  empty `controls` package (#487).
- The `darnit-example` workspace package (never published) and
  `scripts/create-example-test-repo.py`. Plugin authors start from
  `darnit-hello`; the custom step types the tests used moved to the test-only
  `darnit-testchecks` package (#487).
- **BREAKING (Python API only):** unused functions, classes, and modules in
  the core package that no product code called. No behavior change for CLI,
  MCP, or TOML users. Removed import paths:
  - modules `darnit.context.collection`, `darnit.context.inject`,
    `darnit.context.detectors`, `darnit.remediation.helpers`, and
    `darnit.sieve.project_context`, with their `darnit.context` and
    `darnit.remediation` re-exports;
  - `darnit.config`: `resolve_file_for_control`,
    `update_config_after_file_create`, `sync_discovered_file_to_config`
    (`config.resolver`); `discover_and_create_config` (`config.discovery`);
    `init_project_config` and `update_project_config` (`config.loader`; the
    `init_project_config` MCP tool is unchanged); `parse_resource_ref`,
    `get_path_from_ref`, `create_full_config`, and the `ProjectConfig`
    methods `is_control_applicable`, `set_type_exclusions`,
    `get_excluded_controls`, `get_security_contact`, `get_audits`,
    `get_ci_provider`, `get_contributor_agreement_type` (`config.schema`);
    `create_framework_config` and `FrameworkConfig.get_controls_by_domain`
    (`config.framework_schema`); `EffectiveConfig.get_controls_by_domain`
    (`config.merger`); `load_controls_by_name` and
    `register_controls_from_config` (`config.control_loader`);
    `ContextByCategory`, `ContextCategory`, `ExtensionMetadata`,
    `BaselineExtensionConfig`, `CNCFBaselineExtension`, `ProjectExtensions`,
    and `CNCFProjectConfig` (`config.context_schema`);
  - `darnit.context.auto_detect`: `collect_auto_context_with_confidence`,
    `detect_governance_model`, `detect_project_type`,
    `detect_has_subprojects`;
  - `darnit.core`: `PassInfo`, `TemplateInfo`, `register_pass`,
    `get_template`, `list_handlers`, and the `HandlerRegistry` methods
    `register_pass`, `get_pass`, `list_passes`, `register_template`,
    `get_template`, `list_templates`, `discover_templates`, `list_handlers`
    (`core.handlers`); `ExecutionContext.get_or_run_tool`,
    `get_cached_result`, `cache_result`, and its `tool_outputs`,
    `api_responses`, and `cached_results` fields (`core.models`);
    `file_contains` and `make_result` (`core.utils`);
  - `darnit.remediation`: `detect_workflow_checks` (`remediation.github`)
    and `get_context_requirements_for_category`
    (`remediation.context_validator`);
  - `darnit.sieve`: `SieveOrchestrator.verify_batch` and
    `SieveHandlerRegistry.validate_phase`.

### Added

- `get_pass_candidates`, on every framework server beside
  `confirm_pass_candidate`, returns the PASS candidates that match the
  current evidence, with each control's title and requirement, the judged
  files, the reasoning, and the cited passages, one question per candidate,
  and the procedure for asking the operator. A page holds at most 4
  candidates, the most a question tool asks at once. With a remediation
  `run_id` it marks every judged document that run wrote and whether each
  was edited since, on every page. It records nothing. A `submit_judgment`
  finding now carries the control's `evidence_digest`. `/darnit-comply` now judges after improving the generated
  files and asks the operator to confirm candidates before the final audit
  and the pull request; `/darnit-audit` ends with the same step (#681).
- A remediation outcome `changed_not_passing` whose re-check is PENDING
  carries `pending_kind` (`llm_judgment` or `confirmation`), and an apply
  lists those controls in `awaiting`, with a "Next steps" section in the
  report, naming only the repository the caller named. The outcome kinds
  and the commit and pull request gates are unchanged, and such a control
  stays non-compliant (#681).
- `get_judgment_requests`, on every framework server beside
  `submit_judgment`, returns what a coding agent needs to judge the controls
  awaiting a judgment: each control's prompt, analysis hints, and the keys
  of its files in a shared `files` map holding exactly the content
  `submit_judgment` checks citations against. Pages stay under 40,000
  bytes, with `remaining` for the next call, and controls with a stored
  PASS candidate are left out unless `include_judged` is set. The `darnit-audit`
  and `darnit-comply` skills use it instead of the `json` audit output,
  which is about 1 MB and too large for an MCP client's tool result (#644).
  `summary` rows of a PENDING control now carry `pending.kind`, and a PASS
  candidate's model, reasoning, and number of cited excerpts.
- `scripts/quickstart.sh`: one-command setup from source. It installs uv and
  zizmor if they are missing (asking first), installs darnit with the
  versions pinned in `uv.lock`, runs an OpenSSF Baseline level 1 audit, and
  offers to register the MCP server with Claude Code.
- `darnit install --from-source` registers the darnit executable of the
  running installation as the MCP server command. Without it, the entry
  runs the darnit-mcp release on PyPI through `uvx`, even when darnit was
  installed from a source checkout.
- GT-01.01 remediation initializes gittuf locally with a maintainer-confirmed
  SSH key path through a registered plugin handler. It refuses existing
  `refs/gittuf/*` and preserves HEAD, Git configuration, and working-tree files.
- Operator configuration: a user-level TOML file found the same way by the
  CLI, MCP server, and harness (`--operator-config PATH`, else
  `$XDG_CONFIG_HOME/darnit/config.toml` or `~/.config/darnit/config.toml`,
  else built-in defaults). It is the only source of tool settings: plugins,
  MCP servers, pass overrides, custom controls, stores, LLM settings, trusted
  repositories, CI trust rules, and policy. Unknown keys stop the run, a path
  inside the audited repository is refused, and a file writable by others is
  refused under `--strict-operator-config` (on by default in recognized CI).
  Reports record its source and digest.
- `darnit run -f/--framework NAME` selects the framework, as `audit` and
  `harness` do (#507). An unknown name exits 1 instead of reporting a clean
  run over no controls; without the option, `run` audits `openssf-baseline`,
  the same default as `audit`.
- `darnit config show` (resolved operator configuration, digest, permission
  check, and redacted settings), `darnit config trust add|list|remove`
  (edits `[trust].repos`), and `darnit config migrate [REPO] [--force]`
  (writes `.baseline.toml` claims to `.project/darnit.yaml` and prints a
  proposed operator configuration fragment; it never writes operator
  configuration).
- CI trust decisions: in CI a repository is trusted only under the opt-in
  `push-default-branch` rule (GitHub Actions, GitLab CI); pull requests,
  merge requests, and unrecognized CI are untrusted. Locally, `--repo
  HOST/NAMESPACE/NAME` (or an MCP tool's `owner`/`repo`) names the audited
  repository; a checkout's own remotes are never trusted. Reports record the
  decision, its reason, and the CI facts used.
- Assertion outcomes for not-applicable claims from `.project/darnit.yaml`
  (with optional `asserted_by`) and from `.project/` context values that make
  a control not applicable: each claimed control reports `honored`,
  `pending`, or `contradicted`. Operators can confirm a pending claim with
  `confirm_project_data` (`confirm_not_applicable`); confirmations are stored
  operator-side and lapse on expiry or when the claim or its evidence
  changes. Framework controls can declare `contradicted_by` evidence.
- Per-step conclusions (feature 041). Each step type registers a ceiling of
  outcomes it may conclude for its control: `file_exists` and `regex` /
  `pattern` steps may conclude only FAIL, `exec`, `gh_api`, and
  `github_branch_protection` may conclude PASS or FAIL, and `llm_eval` and
  `manual` conclude nothing. A step outcome outside its effective set is
  evidence only and evaluation continues. New step fields in framework TOML:
  `existence` (presence or pattern step whose requirement is literally
  existence; allows PASS), `concludes` (narrows the ceiling), `fail_on_miss`
  (a pattern miss proves failure; otherwise a miss is inconclusive),
  `fail_on_status` (`gh_api` HTTP statuses that prove failure), and
  `promotion` (`{outcome = "pass", corpus, note}`, permission to conclude
  PASS beyond the ceiling, justified by a corpus measurement). A declaration
  that widens a ceiling without a promotion fails when controls load. Plugin
  handlers declare their ceiling at registration; one that declares none is
  evidence only.
- Result statuses `ERROR` and `PENDING`. `ERROR` is a broken measurement
  (platform authorization or rate-limit error, unavailable service, missing
  tool, evaluation error) and carries `error: {class, cause}`; it never
  concludes FAIL, and a later step that concludes still wins. `PENDING`
  carries `pending.kind`: `llm_judgment` (awaiting a model judgment) or
  `confirmation` (a PASS candidate awaiting an operator). Results also carry
  `concluded_by`, and `candidate` / `confirmation` blocks where they apply.
  Level compliance treats FAIL, WARN, ERROR, and PENDING, including a PASS
  candidate, as non-compliant in every driver, report, and attestation.
- `gh_api` step: a status-aware platform API check. Only statuses declared in
  `fail_on_status` prove failure; 401/403 are `ERROR` (`auth`), 429 or a
  rate-limit 403 is `ERROR` (`rate_limit`) even when declared, 5xx,
  transport failures, and undeclared statuses are `ERROR` (`unavailable`),
  and a missing `gh` is `ERROR` (`missing_tool`). Recorded responses let
  tests and the corpus run platform checks offline. A missing `exec` binary
  and a required MCP server that is missing or unusable are now `ERROR`
  instead of FAIL.
- PASS candidates from model judgments. A model judgment never concludes
  PASS. A positive judgment whose cited excerpts all appear verbatim in the
  content the step read becomes a PASS candidate (`PENDING`, kind
  `confirmation`), stored operator-side for an operator- or CI-named
  repository; it counts as non-compliant until the operator confirms it with
  the new `confirm_pass_candidate` MCP tool (every framework server; OpenSSF
  Baseline also accepts `confirm_project_data(confirm_pass_candidate=...)`).
  A confirmed candidate
  reports PASS with `authority: asserted`, `concluded_by: confirmation`, and
  the confirmer, time, and expiry, and lapses when the judged content or the
  control's rubric changes or the confirmation expires. A negative judgment
  is a suggestive FAIL (`concluded_by: llm_judgment`); a judgment citing text
  that is not there leaves the control WARN; a model-service failure is
  `ERROR`.
- `submit_judgment` MCP tool on every framework server: a coding agent
  submits a judgment for a `PENDING` (`llm_judgment`) control with verbatim
  excerpts; darnit re-gathers the evidence, verifies the excerpts, and
  returns a PASS candidate, a model finding, or a rejection naming the
  excerpts not found. The audit and comply skills use it and never state a
  verdict or confirm a candidate without the operator's instruction.
- Reports show an ERROR's class and cause, a PENDING result's kind, and a
  PASS candidate as "not compliant until confirmed" with its model and number
  of cited excerpts. The Baseline attestation predicate adds, within v1,
  `concluded_by`, `pending.kind`, `candidate` (with `confirmed`; a candidate
  keeps status `PENDING` and carries no verdict), `confirmation`, and
  `error: {class, cause}` per control, and `pending`, `pass_candidates`,
  `warnings`, and `errors` counts in the summary and per level.
- Adversarial fixture corpus under `tests/darnit_baseline/corpus/`: small
  repositories with per-control labels (placeholder docs and governance, a
  policy denying any process, a write-all workflow, an empty repository, a
  well-formed reference, and recorded platform scenarios). It measures every
  executed step per control and outcome, fails on any false PASS by a step
  allowed to conclude PASS, and reports promotion eligibility.
  `scripts/corpus_report.py` writes the report (Markdown or JSON); CI runs
  the gate and adds the report to the job summary. A new fixture needs only
  its files and a `labels.toml`.
- Context value standing (feature 042). Every context key resolves to one
  standing: `confirmed` (a person confirmed this exact value), `concluded`
  (an `auto_detect = true` key detected in this run; never persisted),
  `candidate` (a value with an origin that no person confirmed), or
  `unknown`. Only confirmed values and concluded values of `auto_detect =
  true` keys reach control applicability, compliance, remediation,
  attestations, and the harness; a candidate is shown labelled with its
  origin and never consumed.
- Context confirmation records: who (`confirmed_by`), when
  (`confirmed_at`), the candidate value and origin it was based on
  (`basis`, absent when the person typed the value), `last_validated`, and
  an optional `expires_at`. A record applies only to the value it confirmed;
  a hand edit makes the key a candidate again. Records go in
  `.project/darnit.yaml` under `confirmations:` when the operator trusts the
  repository, otherwise in the operator-side store, and nothing is written
  into the repository. In-repository records count whether or not the
  operator trusts the repository. Context definitions accept
  `validity_days`; a confirmation lapses at the earliest of its `expires_at`
  and `last_validated + validity_days`, and operator expiry policy does not
  apply to it.
- `confirm_project_data(confirm_stored=[...], reject_stored=[...])`
  reviews stored values in one call: a rejected `.project/darnit.yaml` value
  is deleted, and a rejected `.project/project.yaml` value is reported with
  its file and field for the person to edit (the file is not changed).
  `get_pending_data` lists these values under `stored_unconfirmed` with
  their locations. `confirm_project_data` also accepts `expires_at`
  (`{key: date}`).
- Frameworks that define context keys but no `confirm_project_data` tool
  (for example Community Specification) get a framework-neutral
  `confirm_project_data` that records context values for that framework's
  keys.
- Remediation policy in operator configuration: `[remediation]` with
  `platform` and `high_impact`, each `prompt` (default; darnit asks and, on
  approval, makes the change), `manual` (darnit only reports the steps), or
  `auto` (darnit applies without asking, still reading first, changing only
  what is needed, and reading back). High-impact changes are repository
  visibility and organization-wide settings. The policy comes only from
  operator configuration, and every remediation report records it.
- `platform_setting` remediation handler: a control declares a requirement on
  a target (`branch_protection`, `repository`, `vulnerability_reporting`), not
  a payload. One platform engine reads the target, plans the minimal change
  without weakening anything, writes under the policy, and reads back. Branch
  protection uses the repository's default branch unless one is named, and a
  requirement already met by classic protection or an active ruleset writes
  nothing.
- Approval by digest. A preview returns a digest for every platform change
  set and plan item; `remediate_audit_findings` and
  `enable_branch_protection` take `approve` with the digests the person
  approved. A change set's digest is bound to the settings it was computed
  from, so a change in between writes nothing and needs a new preview. A batch approval
  never covers a high-impact change, and `dry_run=False` alone approves
  nothing. Remediations marked `safe = false` and steps that cannot be
  previewed exactly need their own approval under every policy.
- Run ids. Every apply records an operator-side run manifest of the files it
  wrote (never inside the checkout). `create_remediation_branch`,
  `commit_remediation_changes`, and `create_remediation_pr` take `run_id`
  (default: the repository's latest run), and every remediation commit
  carries a `Darnit-Remediation-Run: <run_id>` trailer.
- Remediation outcome kinds, one per control: `fixed`, `changed_not_passing`,
  `changed_not_verified`, `unchanged` (with the reason, for example
  `already_exists`), `needs_approval`, `needs_confirmation`, `manual`, and
  `error`. `fixed` requires that something changed and that a re-check of the
  control passes; the re-check does not replace the audit cache. Summaries
  and the commit and pull request steps are derived from these outcomes,
  never from words or symbols in report text. `remediate_audit_findings`
  returns the run as a fenced JSON block after its Markdown report.
- `project_reference` on a `file_create` remediation step names the
  `.project/` field that describes the created file. The reference is
  recorded only for a file created in this run and only into an empty field.
  It replaces the fixed control-to-field table, which recorded some files
  under unrelated fields (a bug report template as the security policy) and
  replaced existing references.
- Exec remediation steps declare `effects = "working_tree"` and `offline =
  true` to be previewed in a scratch copy of the working tree; other exec
  steps are labelled "cannot be previewed exactly".
- `expr_decides` step field: on a handler PASS the step's `expr` alone
  decides, true PASS and false FAIL, within the step's effective set. It is
  accepted only on `exec`, `regex`, and `pattern` steps that have an `expr`.
  The OpenSSF Baseline zizmor steps (OSPS-BR-01.01, OSPS-AC-04.02) set it, so
  a matching finding is FAIL.
- `evidence_fields` on `gh_api` steps: the response body keys kept in the
  step's evidence, and so in reports and attestations; `expr` still sees the
  full response. A step reading a person's account (`/user`, `/user/...`,
  `/users/...`) must declare it.
- Expressions on `exec`, `regex`, and `pattern` steps can read `project`
  (the usable project context values; reading an unconfirmed one is an
  evaluation error), and `file_exists(path)` answers for the audited
  repository (it always answered false). Each step type declares the names
  its expressions may use, and a reference to any other name fails loading.
- Step types declare the settings they read (`settings`) and the names their
  expressions may use (`expression_names`) when they register. A plugin step
  type that declares no settings loads with one warning per step type.

### Changed

- Composite frameworks now fail to load when `include_controls` names an ID
  absent from the source framework. The error lists the missing IDs and the
  source. Update stale IDs in custom framework TOML before loading it (#723).

- OpenSSF Baseline OSPS-AC-02.01 was renamed from `AllowForking` to
  `RestrictCollaboratorPermissions`. It now records the organization's base
  repository permission as evidence and keeps invitation verification manual.
  OSPS-AC-04.01 was renamed from `ExplicitWorkflowPermissions` to
  `RestrictDefaultWorkflowPermissions`. It now checks GitHub's default
  workflow token permissions instead of scanning workflow files, and replaces
  automated workflow edits with manual guidance.
  ([#512](https://github.com/darnitdevorg/darnit/issues/512),
  [#513](https://github.com/darnitdevorg/darnit/issues/513))
- **BREAKING:** the `darnit-reproducibility` plugin is renamed `darnit-amber`:
  package `darnit_amber`, framework and MCP server name `amber`,
  `AmberImplementation`, `amber.toml`. Control ids (`RE-*`), handler names
  (`repro_*`) and the `audit_reproducibility` MCP tool are unchanged (#532).
  Migration:
  - `darnit-mcp` depends on a transitional `darnit-reproducibility` for this
    one release: it has no entry points and only pulls in `darnit-amber`, so
    upgrading `darnit-mcp` replaces the old plugin instead of leaving it
    installed beside the new one. After upgrading, `pip uninstall
    darnit-reproducibility`; the next release drops it.
  - Rename `reproducibility` to `amber` in `darnit audit -f`, `darnit serve
    --framework`, MCP client configurations (server name and framework
    argument), and operator configuration: `[plugins].allowed` and
    `[[compose]] source`.
  - Python code: `import darnit_amber`; `darnit_reproducibility` re-exports
    its top-level names with a `DeprecationWarning` for this release
    (submodules such as `darnit_reproducibility.handlers` are not provided).
  - Upgrading: `darnit-mcp` pins its components to its own version, so
    `pip install -U darnit-mcp` moves `darnit-core`, the plugins and the
    transitional package together; `darnit-amber` and the transitional
    package pin the same way.
- In OpenSSF Baseline assessment attestation predicates, `assessor.name`
  changes from `openssf-baseline-mcp` to `openssf-baseline`, `assessor.uri`
  points to `https://github.com/darnitdevorg/darnit`, `assessor.version`
  derives dynamically from `darnit-baseline` package metadata instead of
  hard-coded `0.1.0`, and `baseline.version` / `baseline.specification` derive
  from the framework TOML metadata (`OSPS v2026.02.19`) instead of `2025.10.10`
  (Refs #494).
- `get_pending_data` gives every question a selector, so a batch of up to 4
  questions is asked in one round of the client's question tool (#650, #655).
  After 0.1.1, free-text questions and choice questions with more than 4
  values had none, so Claude Code switched between the question tool and
  plain text within a batch. (In 0.1.1 a free-text question with two or more
  examples offered the examples as answers, and a choice question showed
  only its first 4 values.) A choice question now offers its first 4 values
  and names every allowed value in the question, any of which can be typed
  under "Other"; a free-text question offers "Skip for now" and "Answer in
  chat" and never a value. `confirm_project_data` refuses those two labels,
  and the `answer_mapping` markers `SKIP` and `ASK_USER_FOR_VALUE`, as a
  value, so an agent that forwards the label its question tool returned
  records nothing for that key. Selector headers are cut at a word boundary
  ("Compiled", not "Compiled Ass"), and a yes/no question's hint is in the
  question instead of next to "Yes".
- The skills ask the person to confirm which repository is being audited
  and name it on every darnit call, the audit included. An audit called
  without `owner` and `repo` does not apply the person's confirmed answers or
  stored PASS candidates, so after answering the data questions a re-audit
  showed the same results. `darnit-comply` re-runs the audit after data is
  confirmed and shows what changed.

- `get_pending_data` and `get_judgment_requests` return a `procedure`: the
  steps a coding agent follows with the result (how to show candidates and
  ask the questions, the exact `confirm_project_data` or `submit_judgment`
  call, and the next call), naming only the repository the caller named.
  A `confirm_project_data` result on the OpenSSF Baseline server ends with
  the next `get_pending_data` call. The `darnit-data`, `darnit-audit`,
  `darnit-comply`, and `darnit-remediate` skills defer to these procedures
  instead of restating them or telling the agent to follow another skill,
  which a client may not load, so `darnit-comply` collected data
  differently from `darnit-data`. The comply and remediate skills now pass
  `owner` and `repo` to `remediate_audit_findings`, and `darnit-comply`
  always calls `get_pending_data` (it used to only when WARN controls
  were waiting on data); with nothing pending it returns `complete`.
  The data procedure's `confirm_project_data` call names `host` as a
  placeholder for repositories not on github.com, maps answers by
  `answer_mapping` (a No on a candidate is the value the person typed,
  never `false`), and keeps the caller's `control_ids` on the next
  `get_pending_data` call.
- **BREAKING:** `register_handlers()` is the one handler registration hook
  for plugins (#451). `darnit-gittuf` and `darnit-reproducibility` rename
  `register_sieve_handlers()` to `register_handlers()`, and their `register()`
  entry points no longer register handlers during discovery;
  `darnit-example` defines only `register_handlers()`; `darnit-csl` no longer
  registers `csl_llm_if_present` when `darnit_csl` is imported (call
  `CommunitySpecImplementation().register_handlers()`, which the framework
  does on every audit and when a framework load needs the step type); `darnit-hello` defines it as a
  no-op. The framework still calls `register_sieve_handlers()` on
  out-of-tree plugins, for compatibility only.
- **BREAKING:** framework loading is strict. An unknown control key, a step
  key that is neither a common step field nor a setting its step type
  declares (a misspelled `fail_on_mis`, for example), an `expr` its step
  type cannot take, and a step naming a step type that is not registered
  fail loading, naming the framework file, control, step, and key. Before,
  they were ignored, or the step was skipped. A pass override or custom
  control in operator configuration that names the step type of a plugin
  that is not installed still loads, and the control is `ERROR`, class
  `missing_tool`.
- **BREAKING:** reproducibility controls no longer PASS from text or
  file-presence signals. The five reproducibility step types may conclude
  only FAIL; the signals they find are evidence for the control's later
  steps, so such a control ends WARN unless a person or a corpus-backed
  promotion concludes it. A workflow mentioning `cosign sign` in a comment
  no longer passes RE-02.02.
- **BREAKING:** an unreadable `requirements.txt`, or one whose include
  cannot be resolved, no longer fails RE-01.01: it shows nothing about
  pinning, so it decides nothing and another manifest may still fail the
  control. This supersedes feature 037 FR-007 for that case.
- OSPS-AC-01.01 keeps only `login` and `two_factor_authentication` from the
  auditor's `/user` record; email, location, company, and biography no
  longer appear in evidence, JSON output, or attestations.
- The `darnit-hello` and `darnit-example` file controls now FAIL when the
  file is missing: they named the unregistered `file_must_exist`, so the
  step was skipped and the control could never fail.
- A repository that builds with a Nix flake in CI and also fetches over the
  network in CI now FAILs RE-02.01. The Nix signal counts only when RE-01.02
  passed, and RE-01.02 no longer concludes PASS on its own, so the fetch is
  no longer outweighed.
- **BREAKING:** `PENDING_LLM` is removed; `PENDING` with
  `pending.kind = "llm_judgment"` replaces it in every output, including MCP
  tool results and JSON reports.
- **BREAKING:** the ActionPlan audit step (`submit_action_result`) no longer
  accepts client-supplied per-control results; the engine records only
  results it produced. MCP clients submit an empty result for the audit step
  and send judgments through `submit_judgment`.
- **BREAKING:** OpenSSF Baseline results change. The controls are
  re-declared under the per-step rules: many controls no longer PASS from a
  file-presence or keyword step and now end WARN or `PENDING`; pattern misses
  are inconclusive instead of FAIL; platform checks use `gh_api`, so token
  and rate-limit problems are `ERROR` instead of FAIL; settings that do not
  measure a requirement (`allow_forking`, `has_issues`, `html_url`) no longer
  conclude PASS; 21 content controls gain an `llm_eval` step. Only license
  presence (LE-03.01), QA-02.01, QA-05.01, and QA-05.02 keep existence steps
  that conclude PASS. The corpus reports zero false PASS.
- **BREAKING:** a context value stored in `.project/` without a matching
  confirmation record, including every value written by an earlier darnit
  version, is a candidate (origin `stored_unconfirmed`) and is no longer
  used. Review them with `confirm_project_data(confirm_stored=[...],
  reject_stored=[...])`.
- **BREAKING:** `confirm_project_data` requires `owner` and `repo` for
  context values (they decide where the record is written) and accepts a
  detected candidate only by digest (`accept_candidates={key: digest}`);
  detection runs again and a digest that no longer matches is refused. Its
  per-key parameters are generated from the server's own framework
  definitions (the Baseline server gains `platform`), and enum parameters
  accept only the key's `values`.
- **BREAKING:** `remediate_community_spec` judgment parameters
  (`code_license`, `governance_mode`, `coc_policy`, `scope`, `coc_contacts`,
  and the other `csl_*` values) no longer default (the code license used to
  default to MIT). An omitted parameter is taken from confirmed context
  only; otherwise the tool writes nothing and reports `confirmation
  required: <key>`.
- **BREAKING:** answers a coding agent submits to an ActionPlan
  `collect_context` step over MCP are used for that run only and are no
  longer saved. Answers a person types into `darnit run` are recorded as
  confirmations.
- **BREAKING:** OpenSSF Baseline `maintainers` and `security_contact` are
  user-judgment keys (`auto_detect = false`): detection only proposes a
  candidate, and they require a person's confirmation. A remediation
  template or `when` clause that reads a context key without a usable value
  stops that control with `confirmation required: <key>` and writes
  nothing, whether or not the control lists the key in `requires_context`
  and whatever `default()` the template uses.
- **BREAKING:** `enable_branch_protection` previews by default
  (`dry_run=True`); applying needs `dry_run=False` and, under the default
  policy, the change set's digest in `approve`. Its branch defaults to the
  repository's default branch (was `main`). Its parameters only tighten
  protection; existing settings are never lowered or removed.
- **BREAKING:** the `api_call` remediation handler is removed, with its
  full-object payload templates. A framework TOML that declares it fails to
  load, naming `platform_setting`.
- **BREAKING:** the remediation properties `requires_confirmation`,
  `dry_run_supported`, and `dry_run_command` are removed; a framework TOML
  that declares one fails to load, naming the replacement (`safe = false`,
  or plan mode with exec `effects`/`offline`). A remediation's preview now
  runs the same handler logic as the apply against the current state and
  writes nothing; it no longer lists the handlers that would be called.
- **BREAKING:** `commit_remediation_changes` stages only the files the
  remediation run wrote, and only while they are unchanged since; ignored
  files are never staged. `add_all` is removed. Remediation never writes a
  file with uncommitted user changes (the preview reports it as
  `user_changes_present`), and `create_remediation_branch` never stashes and
  refuses a detached HEAD, a merge or rebase in progress, or an existing
  branch holding commits without the run trailer. `create_remediation_pr`
  pushes only the remediation branch.
- **BREAKING:** the OpenSSF Baseline OSPS-AC-01.01 (organization two-factor
  authentication, which has no API) and OSPS-LE-01.01 (contributor sign-off,
  DCO or CLA) remediations are manual steps; the OSPS-AC-02.01 remediation,
  which enabled forking, is removed and its manual check steps are the
  guidance. OSPS-LE-01.01 no longer creates or replaces a LICENSE file.
- **BREAKING:** OpenSSF Baseline OSPS-LE-02.01 and OSPS-LE-03.01 create a
  LICENSE only for a confirmed `license_type` (`mit`, `apache-2.0`,
  `bsd-3-clause`, or `other` for manual steps), a new user-judgment context
  key; MIT is no longer a default, and an existing license file is never
  replaced.
- **BREAKING:** `remediate_community_spec` previews by default
  (`dry_run=True`); its README edit appears in the preview and the run
  manifest. CSL-02.01 and CSL-03.01 replace an existing scope or notices
  document, so they are `safe = false` and are written only when the person
  approves the previewed content (`approve=[digest]`).
- **BREAKING:** `darnit run` previews remediation by default and writes files
  or platform settings only with `--apply`. Items that need individual
  approval are asked for on the terminal by digest, and otherwise end as
  `needs_approval`.
- `create_security_policy` writes through the remediation executor and the
  run manifest, never replaces an existing SECURITY.md, and reports the
  control's outcome.
- If the check for unconfirmed project context cannot complete, remediation
  does not run and the error is returned (it used to proceed).
- Reads never write. Audits (every driver), `get_pending_data`, report
  generation, `remediate_audit_findings` in dry run, and the harness collect
  phase no longer create or modify files in the audited repository; the
  write of high-confidence detections from pending-data listing is removed.
  A control's `on_pass` project update (explicit or auto-derived) is no
  longer applied during an audit and is reported as evidence
  `proposed_project_update`. `init_project_config` no longer seeds detected
  values; over MCP it only creates an empty `.project/darnit.yaml` when
  `.project/` is absent.
- `get_pending_data` questions carry a detected value only as a labelled
  `candidate` (`value`, `origin`, `digest`, `label`); command templates and
  answer mappings hold placeholders only. Enum questions list every allowed
  value (no longer truncated to four), and configuration `examples` appear
  only as `format_hint`, never as answer options. Remediation prompts follow
  the same rules.
- A detection step that errored or could not decide produces no value;
  `value_if_fail` applies only to a completed negative answer. A failing
  `gh release list` leaves `has_releases` unknown instead of storing
  `false`, so release-gated controls stay applicable.
- Each context key has one canonical name and vocabulary. The CI provider is
  read and written as `github`, `gitlab`, `azure`, or `other`; stored legacy
  spellings are read canonically (`github_actions` -> `github`, `unknown`
  -> no value).
- darnit writes context values only to `.project/darnit.yaml`, keeps
  comments and sections it does not change, and patches only targeted
  fields when a remediation updates `.project/project.yaml`. It no longer
  replaces an invalid `.project/project.yaml` with a scaffold: when either
  `.project/` file is present but invalid, writes are refused with the
  validation errors, and audit reports list them as warnings.
- **BREAKING:** darnit no longer reads a repository's `.baseline.toml`.
  Nothing in it has any effect: not per-control `status`/`reason` (even for
  a repository the operator trusts), not `extends` (use `--framework`), and
  not `version` or `settings`, which 0.1.1 still honored. When the file is
  present, an audit logs one WARNING and adds the same notice to the report's
  `warnings`, pointing at `darnit config migrate`, which moves its claims to
  `.project/darnit.yaml` and prints an operator configuration fragment for
  its other settings. Its keys are no longer listed in
  `ignored_repository_settings`. `darnit init` no longer creates
  `.baseline.toml`; it explains `.project/` claims and operator
  configuration.
- **BREAKING:** Python API changes from removing `.baseline.toml`:
  `merge_configs(framework, operator=None)` and
  `merge_control(control_id, framework_control, defaults)` take no user
  configuration; `load_effective_config`, `load_effective_config_by_name`,
  `load_controls_from_toml`, and `load_controls_by_name` take no repository
  path, and `load_effective_config_auto(framework_path=None,
  framework_name=None, *, operator=None)` no longer takes one;
  `EffectiveControl` loses `status`, `status_reason`, `from_user`, and
  `is_applicable()`, and `EffectiveConfig` loses `cache_results`,
  `cache_ttl`, `timeout`, and `get_excluded_controls()`;
  `run_checks`/`run_sieve_audit` `apply_user_config` is renamed
  `evaluate_claims` (it still turns `.project/` claim evaluation on or off).
  No MCP tool or CLI parameter served only `.baseline.toml`.
- A not-applicable claim makes a control `N/A` (excluded from the level's
  denominator) only when it is honored: the repository is trusted, an
  explicit claim gives a reason, and no declared evidence contradicts it, or
  an operator confirmed it. Pending claims count as non-compliant and
  contradicted claims have no effect. Remediation skips only honored claims.
- Attestation level compliance uses the same rule as audit reports: WARN,
  ERROR, PENDING, and pending claims are non-compliant. Assertion-backed
  `N/A` results carry `authority: asserted` and `asserted_by`.
- `darnit install --project` warns that a repository-scoped registration lets
  the repository control how darnit is launched; user scope remains the
  default.
- The built-in audit tool's JSON output is now an object (`metadata`,
  `operator_config`, `trust`, `ignored_repository_settings`,
  `unknown_assertions`, `summary`, `results`, and `warnings` when present)
  instead of a bare list of results.
- An `exec` step whose command exits with a code the step does not declare
  reports error class `unexpected_exit` instead of `network` unless stderr
  shows a connection error (name resolution, refused or reset connection,
  unreachable host, TLS or certificate failure). Exit code 127 or "command
  not found" reports `missing_tool`. The step's message gives the exit code,
  the command, and the start of stderr. Before, `grep` exiting 2 on a missing
  directory or `git` exiting 128 outside a repository was reported as a
  network failure (#562).
- **BREAKING:** Witness / in-toto attestation verification moves out of
  `repro_hermetic_build` into a new step type, `repro_witness_attestation`,
  which runs first in RE-02.01 and can conclude only FAIL. It verifies the
  attestations of the successful CI runs for the audited commit (`git
  rev-parse HEAD`), with a signing policy bound to the repository and that
  commit, instead of the latest run on the default branch. It reads network
  events only from a statement whose predicate type is exactly
  `https://in-toto.io/attestation/runtime-trace/v0.1` (`monitorLog.network`),
  plus the existing Witness `command-run` installer scan; a `network` key on
  any other predicate is ignored. A verified attestation that records
  network access concludes RE-02.01 FAIL even when the repository also has a
  Nix or Bazel strong signal. A verified clean trace is evidence only, no
  longer a PASS signal: an empty network log is also what a monitor that
  does not trace sockets records. A missing prerequisite (no `gh`, no
  login, no run, no attestation, `sigstore` not installed) leaves the step
  INCONCLUSIVE with the reason, as before (#553).
- **BREAKING:** the `verify_witness_attestations` step setting moves from
  `repro_hermetic_build` to `repro_witness_attestation`. A pass override or
  custom control that sets it on `repro_hermetic_build` now fails loading
  under strict step settings; set it on the `repro_witness_attestation` step
  instead (#553).

### Fixed

- On a repository with no GitHub Actions workflow file, OpenSSF Baseline
  OSPS-BR-01.01, OSPS-BR-01.02, and OSPS-AC-04.02 report WARN saying no
  workflow files were found and there is nothing to audit, instead of
  `WARN [unexpected_exit]` from zizmor exiting 3 or `grep` exiting 2, and
  zizmor and `grep` are not run, so their `unexpected_exit` log lines are
  gone. A new `darnit-baseline` step type, `github_workflows_present`
  (ceiling `{fail}`), is the first step of the three controls and the first
  in-tree step type to conclude WARN under a `{fail}` ceiling. Because that
  WARN is conclusive, the manual step no longer runs when there is nothing
  to audit; the descriptive WARN is the operator guidance. The result stays
  non-compliant and is not PASS, FAIL, or N/A. It is concluded by that step
  (`concluded_by = "github_workflows_present"`, authority `dispositive`)
  rather than left undetermined, and it replaces an ERROR when zizmor or
  `grep` is not installed. With workflow files present the step is evidence
  only (later steps' indexes move up by one). For OSPS-BR-01.01 an
  `action.yml` or `action.yaml` anywhere in the repository also counts as
  something to audit, since zizmor's `template-injection` audit reads action
  definitions too, so zizmor still runs and reports findings in a standalone
  action. A confirmed non-GitHub `ci_provider` still makes the controls N/A.
  The SC-008 / FR-017 regression guard is narrowed only for these three
  controls, and only for fixtures with no relevant auditable inputs (#584).
- The `attestation` extra requires `sigstore>=4.0.0`. Signing calls
  `SigningContext.from_trust_config`, which sigstore 4.0.0 introduced, so
  a 3.x release no longer satisfies the extra (fixes #606).
- OpenSSF Baseline: a missing document fails again, so remediation plans it
  (#665). OSPS-SA-01.01, DO-03.02, DO-04.01, DO-05.01, DO-06.01, and
  QA-06.02 set `fail_on_miss`, and a pattern step with `fail_on_miss` now
  concludes FAIL when none of the files it lists exists. Before, the miss went
  to a model judgment with only the README, the control stayed PENDING, and
  remediation never created the document. On the wtf-frontend replay
  (`scripts/comply_replay.py`) remediation now writes ARCHITECTURE.md and
  the dependency, testing, and release-verification documents; what it
  writes still needs a judgment and a person's confirmation to pass.
- Configure `fail_exit_codes = [0]` for OpenSSF Baseline OSPS-BR-01.02
  (`grep -rln github.head_ref .github/workflows/`) so exit 0 on a match records
  as non-conclusive evidence without an `unexpected_exit` error class (fixes #647).
- Scope the full-audit cache by trust target: `write_audit_cache` records
  the run's `target` in the cache envelope, and `read_audit_cache` /
  `read_full_audit_cache` enforce a match against `expected_target` so an
  audit cached under a trusted target cannot be reused by an untrusted run
  (fixes #659).
- The OpenSSF Baseline threat model remediation (OSPS-SA-03.02) can be
  previewed, so a batch approval covers it like any other file remediation.
  Its `SUMMARY.md` and `raw-findings.json` recorded the scan time to the
  second, so the preview could never equal the apply and the step needed its
  own approval. They now record the UTC scan date (#673).
- A `fixed`, `changed_not_passing`, or `changed_not_verified` remediation
  outcome now also lists the files kept because they had uncommitted user
  changes (`user_changes_present`). An apply that wrote some files and kept
  others reported only the written ones (#673).
- Case-exact file resolution and deduplication on case-insensitive filesystems
  (macOS APFS, Windows NTFS): `file_exists_handler`, `regex_handler`,
  `llm_eval_handler`, `llm_extract_handler`, and config file discovery verify
  path components against case-exact directory entries, preventing spurious
  matches on lowercase aliases, deduplicating file contents read into
  consultation evidence, and citing exact repository paths (fixes #645).
- The audit report's "Confirm project context" step reads answers confirmed
  operator-side for the repository the audit names (#664). Before, it called
  the pending-context check without the identity, so after every question
  was answered for an untrusted repository the report still asked for all of
  them.
- Control `when` and step `when` now use one evaluator
  (framework-design 5.1.1). A list-valued control `when` such as
  `{ ci_provider = ["github", "gitlab"] }` made the control N/A even when
  the value was in the list, which could make a level compliant; a list now
  means membership. A verification step whose `when` names a key the
  context does not hold now runs instead of being skipped, and a value read
  from the audited repository that no honored claim backs (for example an
  unconfirmed `.project/project.yaml` value) no longer skips a step.
  Remediation handlers are unchanged: a missing key still skips them.
- A not-applicable claim on an operator custom control now checks the
  control's `contradicted_by`. Claim assessment read it only from the
  framework TOML, so a trusted repository's claim was honored even when the
  declared contradicting evidence was present, and `confirm_project_data`
  would confirm it. The audit and the confirmation tool now read the
  framework's controls plus the operator's custom controls.
- `submit_judgment` and `confirm_pass_candidate` audit only the controls
  they check instead of the whole framework (#653). Each call used to run a
  full audit (about 9 seconds on a small repository) and the server handles
  calls one at a time, so the 30 judgments of an OpenSSF Baseline run spent
  over 5 minutes queued. They now take about 0.4 seconds each. The judged
  content and evidence digest are unchanged, and these subset audits no
  longer overwrite the audit cache.
- `remediate_audit_findings` no longer trusts a repository because the
  checkout's origin remote names it. Called without `owner` and `repo`, it
  filled them from the remote and then decided trust from them, so a clone
  of a trusted repository was remediated as trusted (for example, its
  not-applicable claims were honored) although the operator named nothing.
  Trust now comes only from the `owner`, `repo`, and new `host` arguments
  or CI metadata (framework-design 14.2); the remote still addresses
  platform calls. The pending-context guard now reads confirmations for
  that repository too: it used to ignore operator-side confirmations, so
  an untrusted repository could never be remediated.
- gittuf GT-02.01 (`gittuf_commits_signed`) passes only when every checked
  commit has a good signature (`%G?` = `G`). It counted `E` (cannot be
  checked, so any random bytes in a signature packet), `U` (unknown
  validity; for SSH, any key once `gpg.ssh.allowedSignersFile` is set) and
  `X` as signed, and passed a history signed only by revoked or expired
  keys as "All 0 recent commits are signed". Now `N`, `B`, `R`, `Y` and `X`
  are FAIL; `E`, and a signature git is not set up to check (such as SSH
  without `gpg.ssh.allowedSignersFile`), are `ERROR`, class `evaluation`;
  `U` and an empty history are inconclusive.
- gittuf GT-01.02 and GT-02.01 are `ERROR`, class `missing_tool`, when
  `gittuf` or `git` is not installed. They were WARN, as if a person needed
  to check the repository.
- gittuf GT-01.01 fails when `refs/gittuf/policy` is missing. Its
  `git show-ref --verify` exits 128 for a missing ref, not the declared
  fail code 1, so the control was WARN; the step now passes `--quiet`, which
  exits 1.
- The `darnit-mcp` package now provides the `darnit` command, so
  `uv tool install darnit-mcp` and
  `uv tool install git+https://github.com/darnitdevorg/darnit` work; they
  failed with "No executables are provided by package `darnit-mcp`". The
  Claude Code plugin runner and the container's `mcp` command ran a
  `darnit-mcp` executable that no package provides; both now run
  `darnit serve`. The command is `darnit`, so `uvx darnit-mcp` still does
  not work: use `uvx --from darnit-mcp darnit` (#621).
- `darnit plan` and `darnit validate` sort controls without a declared maturity
  level (`level = None`) last instead of crashing with a `TypeError` when
  encountering mixed leveled and unleveled controls. Top-level control
  attributes (`level`, `domain`, `security_severity`) and `tags` are synchronized
  as a single canonical source of truth at schema load time; conflicting
  declarations and non-integer `tags.level` values (including booleans) reject
  loading with validation errors. Composition `include_levels` and `get_controls_by_level`
  now select tag-leveled controls, and `include_tags = { level = N }` selects controls
  that set a top-level level (#568, #589).
- When `cel-python` or `tree-sitter-language-pack` fails to import, the
  error now gives the real cause. Both guards said "not installed" for any
  import error, which was wrong for an installed package with a missing
  dependency or a broken release (#573).
- `darnit install` names the framework in the MCP entry it writes
  (`serve --framework openssf-baseline`). The `uvx` entry runs the
  darnit-mcp release on PyPI, and releases before 0.2.0 serve the first
  installed framework by name, which on a full install is gittuf. The
  command is also logged, so the PATH fallback of `--from-source` is
  visible.
- `darnit serve` with no `--framework` now serves OpenSSF Baseline when it
  is installed, the same default as `darnit audit`. It used to take the
  first installed framework by name, which on a full `darnit-mcp` install
  is `gittuf`, so the MCP entry that `darnit install` writes gave clients
  the gittuf tools. With several frameworks installed and no baseline it
  now asks for `--framework` instead of guessing.
- The `github_branch_protection` handler reports a missing repository
  identity as error class `unavailable`, the class the `gh_api` handler
  uses for the same case (#579). Both messages now say the owner or name
  is unknown instead of assuming a missing git remote, which is one of
  two causes. Spec 3.8 records the rule.
- The `gh_api` step no longer calls the platform when its endpoint needs
  `$OWNER` or `$REPO` and the checkout has no repository identity (no git
  remote). It used to substitute an empty owner, ask for `/repos//name`,
  and report the 404 that came back; a step declaring 404 in
  `fail_on_status` would have turned that into FAIL. It is now `ERROR`,
  class `unavailable`, with a message that says why.
- The non-dev install smoke check reads the audit's JSON output instead of
  grepping the text report, so a reworded message cannot hide a broken
  dependency, and it refuses a `dist/` holding more than one wheel of a
  package (#575).
- A filtered audit is no longer reused as a full one (#542). Only an
  unfiltered audit is cached: a run narrowed by `--tags`, `--include`,
  `--exclude` or a profile does not write the audit cache. Remediation
  reads only a level 3 audit of its framework, through the store the
  audit wrote to, and expires it through that same store after it changes
  something. Before, `darnit audit --tags level=1` left a cache that
  remediation treated as a full audit, and with a configured
  `[stores.cache]` a remediation left the old audit in place. Cache files
  from earlier versions are ignored and rebuilt.
- `darnit audit --profile NAME` now narrows the audit to the controls the
  profile selects. The flag was accepted and then ignored, so every
  control ran. Profiles are read from the loaded framework config, so
  `-f community-spec` and `-f path/to/framework.toml` work too, and
  `darnit profiles` lists the same set. An unknown profile name is an
  error, as is a profile that, with the other filters, leaves nothing to
  audit. `darnit plan --profile` is refused until #568 is fixed; it used to print the full plan.
- Installs without the development dependencies work again (`uv tool install`
  from a checkout, and any install from a built wheel). Two things broke
  them: `tree-sitter-language-pack` 1.6.3, the newest release the old
  `<1.8` cap allowed, installs without an importable module, so every audit
  crashed while loading controls; and `packaging`, which darnit-core imports
  directly and through `celpy.c7nlib`, was not declared (#441), so every
  control with an `expr` was `ERROR`. The cap is now `<1.6.3` and `packaging`
  is a declared dependency.
- An audit evaluates only its own framework's controls. A long-lived process
  such as the MCP server used to evaluate every control an earlier audit had
  registered, so auditing `reproducibility` after `openssf-baseline` returned
  71 controls instead of 5 (#442).

- The `darnit-hello` and `darnit-example` templates and the documentation
  use the registered `file_exists` step type instead of `file_must_exist`
  (#501).
- The OpenSSF Baseline OSPS-LE-02.01 regex step runs: it set `patterns`
  where the handler read `pattern`, so it recorded "Missing pattern" instead
  of the SPDX evidence. The control's outcome is unchanged.
- Tests: no test reaches real Sigstore signing. With the `attestation` extra
  installed, an attestation test started Sigstore's interactive OIDC login
  and hung waiting for a browser; the signer is now stubbed, and any test
  that opens a browser or signs with Sigstore fails at once (#604).

## [0.1.1] - 2026-10-03

### Security

- A repository's own `.baseline.toml` is now treated as untrusted input. By
  default only `version`, `settings`, and `extends` naming a registered
  framework are honored; everything else is ignored with a warning: settings
  that could change what darnit executes or trusts (control `passes`,
  `check`, `remediation`, and `config` overrides, custom controls,
  `control_groups`, `adapters`, `mcp_servers`, `stores`, plugin trust
  settings, and `extends` file paths) and per-control `status`/`reason`
  exclusions, which would let the audited party remove controls from its own
  compliance result. These settings are moving to operator
  configuration that lives outside the audited repository.
  See GHSA-96qw-w4fw-5hcm.

### Removed

- Top-level `openspec/` directory. The 25 architectural specs that lived under
  `openspec/specs/<topic>/spec.md` were rehomed; the 12 archived proposals
  under `openspec/changes/archive/` were dropped (history preserved in `git log`).
- `scripts/generate_docs.py` and the `docs/generated/` output directory.
- The `doc-generation` job in `.github/workflows/ci.yml` and the
  "Generated docs are up to date" step in `.github/workflows/release.yml`.
- The "Generated docs" gate (item 4) from the Development Workflow in the
  project constitution.
- Pre-commit hook patterns referencing the openspec path.

### Added

- `docs/architecture/` directory containing the 25 rehomed architectural reference
  specs (including the authoritative `framework-design.md`), plus a one-screen
  `README.md` index. These are static reference documentation, not in-flight
  feature specs (those live in `specs/`).
- `specs/017-org-wide-audit-pipeline/` containing the previously in-flight
  openspec proposal, migrated to the speckit spec/plan/tasks layout, with the
  two openspec spec-delta files preserved under `specs/017-org-wide-audit-pipeline/deltas/`.
- This `CHANGELOG.md` file.

### Changed

- The authoritative location of the framework-design specification has moved
  from `openspec/specs/framework-design/spec.md` to
  `docs/architecture/framework-design.md`. The project constitution,
  PR template, `.pre-commit-config.yaml`, `scripts/validate_sync.py`, and
  every reference in `ARCHITECTURE.md`, `CLAUDE.md`, the `docs/` tree, and
  `packaging/README.md` are updated accordingly.
- `scripts/validate_sync.py` was trimmed: the two openspec-dependent checks
  ("Spec Exists" and "Docs Freshness") were removed; the three
  openspec-independent checks (TOML Schema, Pass Types Sync against
  `docs/architecture/framework-design.md`, SARIF Source) are retained.
- The project constitution is bumped to v1.2.0 with a Sync Impact Report
  block documenting the Workflow gate changes and the spec relocation.
- The `_PRUNE_DIRS` set in `packages/darnit-baseline/src/darnit_baseline/remediation/scanner.py`
  no longer lists `"openspec"`.

> **For downstream integrators:** Any tooling that referenced `openspec/...`
> paths will need to update. The constitution's "spec sync" Workflow gate
> continues to apply but is now scoped to TOML schema, handler-name registry,
> and SARIF-from-TOML invariants only -- the openspec-specific "Spec Exists"
> and "Docs Freshness" checks have been removed. See the feature documents
> under `specs/016-openspec-migration/` for the full migration record.
