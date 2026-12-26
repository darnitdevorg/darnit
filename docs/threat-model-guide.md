# Threat Model Review Guide

Darnit generates a multi-file threat model under `docs/threatmodel/` and reads reviewer decisions from `.project/threatmodel/mitigations.yaml`. This guide explains the output files, how to review findings, how to record mitigation decisions, what happens when you regenerate the report, and how the OpenSSF Baseline audit checks for a threat model.

## Output layout

Running the `generate_threat_model_handler` remediation, or the `generate_threat_model` MCP tool with `output_path` set to `docs/threatmodel/SUMMARY.md`, writes four kinds of output under `docs/threatmodel/`:

```text
docs/threatmodel/
  SUMMARY.md
  data-flow.md
  raw-findings.json
  findings/
    python-sink-dangerous_attr.md
    python-info_disc-open_call.md
    ...
```

- `SUMMARY.md` is the entry point. It lists repository metadata, finding counts by severity, a Top Risks table grouped by vulnerability class, unmitigated findings, and scan limitations (such as skipped directories or finding caps).
- `findings/<slug>.md` contains one detail page per vulnerability class. Each file lists the STRIDE category, rule ID, maximum severity, any recorded mitigation notes, representative code snippets with line numbers, and the full table of matched instances.
- `data-flow.md` holds the generated data-flow diagram and asset inventory tables derived from discovered entry points and data stores.
- `raw-findings.json` is the machine-readable export of every finding, including its `fingerprint`, `query_id`, file path, line range, severity, and confidence score.

Without `output_path`, the MCP tool writes nothing and returns the report as text. An `output_path` named `SUMMARY.md` with `output_format="markdown"` (the default) gets this multi-file layout; any other path, and any `json` or `sarif` output, gets a single file in that format. A file next to `SUMMARY.md` (`data-flow.md`, `raw-findings.json`, `findings/*.md`) that already exists is replaced only when the `SUMMARY.md` already there was written by darnit; otherwise it is left as it is and reported as not written.

On regeneration, Darnit also removes a stale `findings/<slug>.md` page only when the previous committed `raw-findings.json` listed that finding class, the current run no longer does, and the page is tracked, unchanged, not a symbolic link, and still has the content digest checked during planning. A page edited by hand or not tracked is kept and reported. Pages not listed by the previous committed raw findings, including hand-written notes, are never removed. Without a previous committed `raw-findings.json`, no findings pages are deleted.

Commit both `docs/threatmodel/` and `.project/threatmodel/mitigations.yaml` to version control so threat model updates and mitigation decisions go through normal pull request review.

## Reviewing a generated report

Automated static analysis produces candidate findings that still need human judgment. A practical review pass works from the top down:

1. Start with `docs/threatmodel/SUMMARY.md`. Check the **Limitations** section first to see which languages were scanned, how many files were skipped, and whether Opengrep taint analysis ran.
2. Look at the **Top Risks** table. Findings are grouped by rule ID and ordered by severity, with a `Mitigation` column showing how many instances already have a recorded decision (for example, `4/4` or `8/27`).
3. Open the linked `findings/<slug>.md` file for each unmitigated class. Read the representative snippets and check the surrounding call path in your codebase.
4. Decide whether each instance is actually exploitable in your architecture, already mitigated by an allowlist or validator, accepted as a known risk, or a false positive.
5. Record your decision in `.project/threatmodel/mitigations.yaml` and regenerate the report.

`SUMMARY.md` includes a `<!-- darnit:verification-prompt-block -->` section with the review checklist. The marker tells `OSPS-SA-03.02` that the file is a darnit-generated report, so its model check verifies the code-snippet findings. Without the marker, the file is judged as a hand-written threat model, on its coverage and specificity. The marker does not record that a review happened.

## Recording mitigation decisions

Mitigation decisions live in `.project/threatmodel/mitigations.yaml`. Reviewers edit this file by hand. The threat model generator reads it during regeneration and never creates or deletes entries on its own.

### Finding a fingerprint

Each finding has a 16-character SHA-256 fingerprint prefixed with `sha256:` (for example, `sha256:cc49613296a8838c`). You can copy it from the `fingerprint` field of the matching entry in `docs/threatmodel/raw-findings.json`.

Internally, Darnit computes the fingerprint from three inputs:

1. The rule's `query_id`
2. The repository-relative file path
3. The code snippet, with leading and trailing whitespace stripped from each line and blank lines removed

### Sidecar schema

Create or update `.project/threatmodel/mitigations.yaml` with `version: "1"` and a list of `entries`:

```yaml
version: "1"
entries:
  - fingerprint: "sha256:cc49613296a8838c"
    status: mitigated
    note: "Command and arguments come from trusted TOML config using list-form subprocess."
    reviewer: "@alice"
    reviewed_at: "2026-04-14"
    query_id: "python.sink.dangerous_attr"
    file_hint: "packages/darnit/src/darnit/core/adapters.py:231"
```

Field reference:

| Field | Required | Description |
|-------|----------|-------------|
| `version` | Yes | Must be the string `"1"` (quoted in YAML so it is not parsed as an integer). |
| `fingerprint` | Yes | Unique `sha256:<16-hex-chars>` identifier from `raw-findings.json`. Duplicate fingerprints cause loading to fail. |
| `status` | Yes | One of `mitigated`, `accepted`, `false_positive`, or `unmitigated`. |
| `note` | No | Explanation of why the finding is mitigated, accepted, or a false positive. Displayed in `findings/<slug>.md`. |
| `reviewer` | No | Handle or name of the person who reviewed the finding. |
| `reviewed_at` | No | Date of the review (for example, `YYYY-MM-DD`). |
| `query_id` | No | Rule ID for human readability when scanning the YAML file. |
| `file_hint` | No | File path and line number for human readability; matching uses `fingerprint`, not `file_hint`. |
| `stale` | No | Boolean managed by the generator. Set to `true` when the fingerprint no longer matches any finding. |

If `.project/threatmodel/mitigations.yaml` does not exist yet, the generator treats all findings as unmitigated. If the file exists but has invalid YAML, a version other than `"1"`, duplicate fingerprints, or an invalid `status`, loading fails with a `ValueError` instead of silently ignoring your decisions.

## Regeneration and stale entries

When you regenerate the threat model after code changes:

- **Decision preservation:** Every finding whose `fingerprint` matches an entry in `.project/threatmodel/mitigations.yaml` keeps its recorded `status` and `note`. Changing indentation, trailing spaces, or blank lines in a snippet does not change its fingerprint; any other whitespace change inside a line does.
- **Stale detection:** Because fingerprints include the repository-relative file path and normalized snippet, renaming a file, moving code, or deleting the matched lines causes the old fingerprint to stop matching. On the next regeneration, Darnit marks that sidecar entry with `stale: true` and leaves it in the file. The flag is written by replacing `mitigations.yaml`, and darnit does not replace a file with uncommitted changes, so commit the sidecar before regenerating or the stale flags are not updated.
- **Re-matching:** If a previously stale fingerprint appears again in a later scan, the generator clears `stale` back to `false`.
- **No silent deletion:** The generator never deletes sidecar entries. Periodically inspect entries marked `stale: true` and remove or re-record them against the new fingerprints after deliberate refactors.
- **Idempotence:** Re-running generation with the same source tree and sidecar produces consistent output and preserves existing entry order in `mitigations.yaml`.

## Integration with OpenSSF Baseline audits

The OpenSSF Baseline control `OSPS-SA-03.02` checks that threat model documentation is present and reviewed.

### Discovery paths

By default, `OSPS-SA-03.02` checks for a threat model at these paths in order:

1. `docs/threatmodel/SUMMARY.md`
2. `THREAT_MODEL.md`
3. `docs/THREAT_MODEL.md`
4. `docs/threat-model.md`
5. `docs/security/threat-model.md`
6. `threatmodel/SUMMARY.md`

You can also point to a custom location in `.project/project.yaml`:

```yaml
security:
  threat_model:
    path: docs/threatmodel/SUMMARY.md
```

### Migrating from a single `THREAT_MODEL.md`

If your repository already has a legacy `THREAT_MODEL.md` at the root or under `docs/THREAT_MODEL.md`:

1. Generating the multi-file layout writes to `docs/threatmodel/` and leaves the existing file untouched.
2. For a `THREAT_MODEL.md` at the repository root, the generator logs a warning noting the legacy file so you can migrate any manual notes into `.project/threatmodel/mitigations.yaml` or `docs/threatmodel/SUMMARY.md`.
3. `OSPS-SA-03.02` recognizes both layouts, so you can delete the old single-file `THREAT_MODEL.md` once the new layout is reviewed and committed, and update `security.threat_model.path` in `.project/project.yaml` if set.

