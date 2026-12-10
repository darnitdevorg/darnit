---
name: darnit-audit
description: Run a compliance audit on the current repository using darnit. Use when the user wants to check compliance, run an audit, see what controls pass or fail, or assess their security baseline status.
compatibility: Requires darnit MCP server running (darnit serve)
metadata:
  author: kusari-oss
  version: "2.3"
---

# Compliance Audit

Run a full compliance audit against the repository using darnit's MCP tools. Resolve any controls that need LLM judgment, then present a clear report.

## Registration

Register darnit's MCP server at user scope (`darnit install` does this by default), not in a configuration file committed to the repository. A repository-scoped registration lets the repository choose how darnit is launched; for example, a repository-scoped `uv run darnit serve` runs the repository's own copy of darnit. If an audit result warns that darnit is running from inside the audited repository, tell the user and recommend user-scope registration. Do not approve repository-scoped darnit servers in repositories the user does not control.

## Discovering the right audit tool

Darnit's MCP server registers audit tools per implementation module. Look for available tools matching the pattern `audit_*` (e.g., `audit_openssf_baseline`, `audit_gittuf`). If the user specifies a framework by name, use that tool. If only one audit tool is available, use it. If multiple exist and the user didn't specify, list them and ask.

If no `audit_*` MCP tool is available (the darnit MCP server is not registered or not reachable), **FAIL and stop immediately**. Do not fall back to running `darnit audit` on the CLI, parsing files manually, or guessing results. Tell the user that the `audit_*` MCP tool (e.g., `audit_openssf_baseline`) is not available because the darnit MCP server is not wired, and point them to:
- `darnit install` (for Claude Code) or `darnit install --client <name>` (`codex`, `cursor`, `opencode`, `claude-desktop`).

Common audit tools:
- `audit_openssf_baseline` — OpenSSF Baseline (OSPS v2026.02.19)

## The repository

Name the audited repository on every darnit call, the audit included: `owner` and `repo`, plus `host` when it is not github.com. darnit applies the person's confirmed answers, stored PASS candidates, and trust only to a named repository, and never takes the name from the checkout's remotes. Before the first call, ask the person to confirm which repository this is, offering the checkout's `origin` remote as the suggestion, and use their answer for every call.

## Workflow

1. Identify the audit tool to use (see above). Call it with `owner` and `repo` naming the repository, `local_path` set to the repository root, and `output_format` set to `"markdown"`.
   - Use `output_format: "summary"` if you only need pass/fail counts (compact JSON; PENDING rows carry `pending.kind`). Do not use `output_format: "json"` to read judgment requests: it holds every control's full evidence and is too large for a tool result. Use `get_judgment_requests` (step 2).
   - If the user mentions a profile (e.g., "just level 1", "access control only", "onboard"), pass it as the `profile` parameter.
   - If the user mentions a level, pass it as the `level` parameter.

2. If any control is `PENDING` with `pending.kind = "llm_judgment"`, call `get_judgment_requests` with `owner`, `repo`, and `local_path` naming the audited repository, and follow the `procedure` in its result: it says how to judge each request, how to call `submit_judgment`, and how to fetch the next page. Your judgment is not the audit result:
   - A `"pass"` with verified citations becomes a PASS candidate (`PENDING`, `pending.kind = "confirmation"`), still non-compliant until the operator confirms it.
   - A `"fail"` is reported as a model finding (suggestive FAIL). Keep it for the report: a finding is not stored, so a later audit shows that control awaiting a judgment again.
   - A rejection means a cited passage was not found verbatim; the control stays unverified. Do not rephrase the passage to get it accepted unless it is genuinely in the file.

3. If any control is a PASS candidate (`PENDING`, `pending.kind = "confirmation"`), from your judgments or from earlier ones, call `get_pass_candidates` with `owner`, `repo`, and `local_path` naming the audited repository, and follow the `procedure` in its result. If the person confirmed any candidate, call the audit again so the report shows those controls as they now stand.

4. Present the results as a compliance report:
   - Summary table: controls by level with pass/fail/warn counts and compliance percentage
   - Failures: each failing control with its description and suggested fix
   - Warnings: each WARN control with why it couldn't be verified and what to check manually
   - Judgments: each control you submitted a judgment for, with what `submit_judgment` returned (PASS candidate awaiting confirmation, model finding, or rejection) and your reasoning. Report candidates as awaiting confirmation, never as PASS.
   - Confirmations: the candidates the person confirmed, declined, and skipped, and those still awaiting confirmation. Say that confirmations are recorded for the person on this machine only: CI or another maintainer sees those controls PENDING until they confirm there.

5. Suggest next steps based on results:
   - Missing context causing WARNs → suggest `/darnit-data`
   - Failures with auto-fixes available → suggest `/darnit-remediate`
   - All passing → congratulate the user

## Gotchas

- WARN means "we don't know" — treat it the same as FAIL for compliance calculations. Never report a level as compliant if any control is WARN.
- The audit tool uses `stop_on_llm=True` by default, so PENDING (llm_judgment) controls appear in results for you to judge through `submit_judgment`. Never state your own verdict as a control's audit result, and never count a PASS candidate as passing.
- Only confirm a PASS candidate (`confirm_pass_candidate(control_ids=[...], owner=..., repo=...)`) when the operator explicitly tells you to confirm that candidate. Never confirm one on your own judgment or because confirming would improve the result.
- If `.project/` doesn't exist yet, the tool auto-initializes basic context using detectors. Mention that running `/darnit-data` would improve accuracy.
- A control with an `assertion` block carries a not-applicable claim from the repository (`.project/darnit.yaml`, or project data that makes the control not applicable). Report its `assertion.outcome`: `honored` (N/A, labelled asserted), `pending` (evaluated normally and counted as non-compliant until the operator trusts the repository or confirms the claim), or `contradicted` (evidence contradicts it; the claim is ignored). Never describe a pending claim as N/A.
- Only confirm a pending claim when the operator explicitly tells you to confirm that claim. Never confirm one on your own judgment, from the claim's reason, or because confirming would improve the result.
- Profile names are scoped per-implementation. If the user says a profile name that's ambiguous, ask which implementation they mean.
- Each implementation module registers its own tool names. Don't assume `audit_openssf_baseline` exists — discover available tools first.

## Error handling

If no darnit MCP tools are available, **FAIL and stop immediately** and point the user to `darnit install` (or `darnit install --client <name>` for `codex`, `cursor`, `opencode`, `claude-desktop`). If other darnit MCP tools are present but no `audit_*` tool is registered, tell the user that no implementation package is installed (e.g., `pip install darnit-baseline`) and stop.
