---
name: darnit-comply
description: Run the full compliance pipeline — audit, collect data, remediate failures, and create a PR. Use when the user wants to fix all compliance issues, bring a repo into compliance end-to-end, or run the complete compliance workflow.
compatibility: Requires darnit MCP server running (darnit serve) and gh CLI for PR creation
metadata:
  author: kusari-oss
  version: "2.5"
---

# Full Compliance Pipeline

Orchestrate the complete audit-to-PR workflow with minimal MCP round-trips. Let the tools handle the plumbing; add value by enhancing generated content.

## Registration

Register darnit's MCP server at user scope (`darnit install` does this by default), not in a configuration file committed to the repository. A repository-scoped registration lets the repository choose how darnit is launched; for example, a repository-scoped `uv run darnit serve` runs the repository's own copy of darnit. If an audit result warns that darnit is running from inside the audited repository, tell the user and recommend user-scope registration. Do not approve repository-scoped darnit servers in repositories the user does not control.

## Required MCP tools

This workflow requires `audit_*` (e.g., `audit_openssf_baseline`) and `remediate_audit_findings` from the darnit MCP server. If these MCP tools are not available (the darnit MCP server is not registered or not reachable), **FAIL and stop immediately**. Do not fall back to CLI commands, manual file inspection, or agent-inferred fixes. Tell the user which MCP tool was missing (`audit_*` / `remediate_audit_findings`) and how to wire it:
- `darnit install` (for Claude Code) or `darnit install --client <name>` (`codex`, `cursor`, `opencode`, `claude-desktop`).

## Discovering tools

Darnit registers tools per implementation module. Look for available tools matching `audit_*` for the audit step, and `remediate_audit_findings` for remediation. If the user specifies a framework, use those tools. If only one set is available, use it. If multiple exist, ask.

## The repository

Name the audited repository on every darnit call, the audit included: `owner` and `repo`, plus `host` when it is not github.com. darnit applies the person's confirmed answers, stored PASS candidates, and trust only to a named repository, and never takes the name from the checkout's remotes. Before the first call, ask the person to confirm which repository this is, offering the checkout's `origin` remote as the suggestion, and use their answer for every call.

## Workflow

### 1. Initial audit

Call the appropriate `audit_*` tool with `owner` and `repo` naming the audited repository, `output_format: "summary"`, and any profile the user mentioned. The "summary" format returns compact JSON; PENDING rows carry `pending.kind`. Do not use `output_format: "json"`: it is too large for a tool result. Present a brief summary: total controls, pass/fail/warn counts, compliance percentage.

### 2. Judgments

If any row has `pending.kind = "llm_judgment"`, call `get_judgment_requests` with `owner`, `repo`, and `local_path` naming the audited repository, and follow the `procedure` in its result until `remaining` is empty. Never state your own verdict as the audit result: a `"pass"` becomes a PASS candidate that stays non-compliant until the operator confirms it. Keep every `submit_judgment` result with `status: "finding"` for the final report: a finding is not stored, so a later audit shows that control awaiting a judgment again.

### 3. Collect data

Tell the user you'll collect project data, then call `get_pending_data` with `owner`, `repo`, and `local_path` naming the audited repository, and follow the `procedure` in its result until `status` is `"complete"` or the user says to skip the rest.

### 4. Remediation plan

If data was confirmed in step 3, call the audit again (same arguments) and show what changed: confirmed answers can make controls pass or not applicable.

If there are FAIL controls with auto-fixes:
- Call `remediate_audit_findings` with `dry_run: true`, and `owner` and `repo` naming the audited repository
- Read the fenced JSON block after the report: its `plan` lists each item's `file_changes`, `change_sets`, `requires_individual_approval`, and `digest`
- Present every file change; every platform change set with each field as `before -> after`, its `impact_notes`, and its digest; and every item that needs individual approval. Show a high-impact change (repository visibility, organization settings) on its own with its impact
- Ask the person which changes to apply, asking separately about each platform change set and each item that needs individual approval

If no failures or no auto-fixes: report the status and list manual steps. Skip to step 8.

### 5. Apply fixes (if confirmed)

Call `remediate_audit_findings` with:
- `owner` and `repo` naming the audited repository
- `dry_run: false`
- `approve: [...]`: only the digests the person approved, copied from the preview
- `branch_name: "fix/compliance"` (or `"fix/compliance-{profile}"`)
- `auto_commit: true`

`dry_run: false` is not an approval: never pass it instead of asking, and never pass a digest the person did not approve. Report outcomes as the tool states them: `needs_approval` (not written), `manual` (give the person the steps), `unchanged` with `stale_preview` (preview again and re-ask).

This single call creates the branch, applies all remediations, and commits.
Do NOT make separate calls to `create_remediation_branch` or `commit_remediation_changes`.

### 6. Enhance generated files (value-add)

Read the generated template files and improve them with project-specific content:
- Fill in real project details (maintainer names, security contact, CI/CD specifics)
- Improve language and formatting
- Make templates feel like real documentation rather than boilerplate

Leave enhanced files uncommitted in the working tree: darnit tools commit only content written directly by remediation, and `commit_remediation_changes` commits only files whose content still matches what remediation wrote (framework-design 15.7). Keep track of every file you changed so you can report it in step 9 before offering a PR.

### 7. Judge what changed

Remediation's documents are not compliant until judged and confirmed: their outcomes are `changed_not_passing` with `pending_kind`. After step 6, call `get_judgment_requests` with `owner`, `repo`, and `local_path` and no `control_ids`, and follow its `procedure`. Judge after improving the files, not before: an edit changes the evidence and makes an earlier candidate stale. Do not judge again a control you received a finding for in this run unless its files changed since; keep each new finding. If a control cannot be judged, say why.

### 8. Confirm

Call `get_pass_candidates` with `owner`, `repo`, `local_path`, and `run_id` set to the apply's `run_id` (from the fenced JSON block of step 5; omit it if nothing was applied), and follow its `procedure`.

### 9. Final audit, PR, and report

Call the audit again (same arguments as step 1).

Before offering to create a pull request:
1. List any files enhanced in step 6 (left uncommitted in the working tree) and ask the person to review them.
2. State plainly that the pull request will not contain them: `create_remediation_pr` pushes only what remediation committed. The person commits and pushes their reviewed edits to the PR branch after it is opened.
3. Note that the judgments and confirmations in steps 7–8 describe these uncommitted working-tree versions rather than the generated template versions.

Ask if the user wants a PR. If yes, call `create_remediation_pr` and display the URL.

Show the before/after comparison and the changes made, then list separately: controls that pass; controls awaiting the person's confirmation; controls awaiting a judgment, with why; controls you judged as not meeting the requirement, with the finding and what the person would need to change; the uncommitted enhanced files reviewed above; and the remaining manual items. Say that confirmations are recorded for the person on this machine only: CI or another maintainer sees those controls PENDING until they confirm there.

## Gotchas

- Always show the remediation plan and get confirmation before applying changes. Never auto-apply.
- Use `output_format: "summary"` for audits to keep token usage low.
- Do NOT run an audit just to feed `remediate_audit_findings`: it audits internally. The one audit after collecting data (step 4) is for showing the person what changed.
- Do NOT call `create_remediation_branch` or `commit_remediation_changes` separately — use the built-in `branch_name` and `auto_commit` params.
- Darnit tools commit only content written directly by remediation itself. Files improved by the agent in step 6 stay uncommitted in the working tree for the person to review and commit after the PR is opened.
- Unsafe remediations, steps that cannot be previewed exactly, and high-impact platform changes run only when the person approved their own digest; a batch approval never covers them.
- Platform changes follow the operator's `[remediation]` policy (`prompt`, `manual`, or `auto`), stated in the report. Never try to change it from the repository.
- If any step fails, report what was accomplished and suggest continuing manually.
- Never leave the repository in a broken state — if remediation partially applied, report which files changed.
- A control with an `assertion` block carries a not-applicable claim from the repository (`.project/darnit.yaml`, or project data that makes the control not applicable). Report its `assertion.outcome`: `honored` (N/A, labelled asserted), `pending` (evaluated normally and counted as non-compliant until the operator trusts the repository or confirms the claim), or `contradicted` (evidence contradicts it; the claim is ignored). Never describe a pending claim as N/A.
- Only confirm a pending claim when the operator explicitly tells you to confirm that claim. Never confirm one on your own judgment, from the claim's reason, or because confirming would improve the result.
- The same holds for PASS candidates (`confirm_pass_candidate(control_ids=[...], owner=..., repo=...)`): confirm one only on the operator's explicit instruction to confirm that candidate.
- Tool names vary by implementation. Don't hardcode — discover available tools.
