# Conformance suite

The conformance suite checks that a darnit consumer reports audit results the
way darnit does. A consumer is anything that runs a darnit audit and reports
it: the MCP audit tool, the harness, or a coding agent running a darnit
skill. Onboarding a new client, such as Codex, Cursor or OpenCode (#388),
means running the suite and attaching its report to the onboarding PR.

## The contract

`darnit.conformance.ControlResult` is the shape every consumer reports for
each control. Specification: framework-design.md, Section 10.6.

| Field | Rule |
| --- | --- |
| `id`, `details`, `level` | Required. A control appears once. |
| `status` | `PASS`, `FAIL`, `WARN`, `N/A`, `ERROR` or `PENDING`. |
| `error` | Required on `ERROR`, with `class` and `cause`. |
| `pending` | Required on `PENDING`, with `kind` `llm_judgment` or `confirmation`. |
| `candidate` | Required when `pending.kind` is `confirmation`. |
| `authority` | When present: `dispositive`, `suggestive` or `asserted`. |

Other keys are allowed, so a new result field does not break the contract.
`contract_errors(results)` lists every result that breaks it. Pass
`expected_control_ids` when a fixture declares its controls, so a control
omitted by both paths is still reported as missing.

## Running it

Offline, with no network or API keys:

```bash
uv run pytest -m conformance
```

This runs the Tier 1 comparison, which audits each fixture under
`tests/darnit/conformance/fixtures/` through the MCP tool and the harness,
plus the Tier 2 backend, parser and diff tests.

The command writes `parity-artifacts/conformance-report.json`, including on a
failed or empty comparison run. This directory is ignored by Git. To choose
another report location:

```bash
DARNIT_CONFORMANCE_REPORT=conformance-report.json uv run pytest -m conformance
```

Tier 2 runs a real coding agent (Claude Agent SDK or OpenAI). It stays in the
environment-gated `parity-tier2` and `parity-tier2-openai` workflows, which
write `conformance-report.json` into the uploaded `parity-artifacts`.

## End-to-end checks

### Real MCP server, without a model

From the checkout being tested:

```bash
uv sync --frozen --extra dev
uv run pytest tests/integration/test_mcp_server.py -q
```

These tests start an actual `darnit serve` subprocess and connect an MCP
client over stdio. They check tool discovery, audit results against the
conformance contract, filtering, context confirmation, and error handling.
The tests use temporary repositories and require no model API key.

For connecting your own Claude Code or Cursor client, see
[MCP Server Development](../CONTRIBUTING.md#mcp-server-development).

### Live Claude agent

Install the existing Tier 2 adapter:

```bash
uv sync --frozen --extra dev --extra parity-tier2
```

Set `ANTHROPIC_API_KEY` in your terminal environment. Then start with one
fixture and four agent turns:

```bash
uv run python -m tests.darnit.conformance.tier2.run \
  --backend claude_agent_sdk \
  --fixture-glob all_pass_repo \
  --max-turns 4 \
  --artifact-dir parity-artifacts/claude-live
```

This uses the runner's default model; use `--model` to select an approved
model. The Claude adapter connects to a real DARNIT MCP server and permits
the audit tool. This run uses the paid API; the turn cap is not a dollar cap.
Without the key, the runner stops with setup-error exit code 3.

Inspect `conformance-report.json` and the fixture's `mcp_tool_result.json`,
`skill_final_message.md`, and `diff_report.md` under the artifact directory.
Exit 0 means conformance passed; a nonzero exit needs investigation. A
`--dry-run` uses a placeholder agent summary and can fail the comparison;
it only exercises the runner and artifact writing.

GitHub runs retain the existing manually dispatched, approval-gated
[`parity-tier2`](../.github/workflows/parity-tier2.yml) and
[`parity-tier2-openai`](../.github/workflows/parity-tier2-openai.yml)
workflows. Their original setup rationale is in the
[Tier 2 quickstart](../specs/028-audit-parity-tests/quickstart.md#tier-2-dispatch-via-github-actions-authorized-reviewers-only).
Historical quickstart examples use `tests/darnit/parity`; use the
`tests.darnit.conformance` module path above for this checkout.

## The report

`darnit.conformance.ConformanceReport` records the tier, the reference and
candidate clients, the darnit version, and, per fixture, the controls
compared, the drift and any contract errors.

A fixture passes when it compares at least one control, its agreement and
drift counts are consistent, and it has no contract errors. Tier 1 permits
only a pending reference result resolved by the candidate to a known status.
Tier 2 requires matching statuses. Missing controls and duplicate drift IDs
never pass, even if an input labels their drift as allowed.

The report passes when it has uniquely named fixtures, every fixture passes,
and `suite_errors` is empty. A failed pytest session is recorded there, so a
passing fixture comparison cannot hide another failed test. `passed` is
recomputed when a report is loaded, never read from the file.

## Current scope

Tier 1 validates the full result shape from both the MCP tool and harness.
Tier 2 validates the reference tool's full shape, then compares the agent's
Markdown summary by control ID, status and counts. The summary does not
contain the full evidence and authority fields needed to validate an agent's
structured result contract. That output format needs maintainer agreement.

The issue also mentions a source enum. `SieveResult.source` currently stays
internal; `to_legacy_dict()` does not emit it. This contract follows the
existing public payload. Publishing a source field needs agreement on its
values and meaning.

Live runs retain the existing manual, environment-gated workflows. Scheduling,
credential ownership and model budgets remain follow-up decisions for the team.
