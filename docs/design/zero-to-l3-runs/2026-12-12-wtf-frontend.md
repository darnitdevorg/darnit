# Run 1: wtf-frontend, 2026-12-12

- Run repository: `mike-throwaway/wtf-frontend-l3-20261212-144211` (public)
- Source: whiskeytastingfoundation/wtf-frontend at 939e838 (pre-compliance)
- darnit: 32262852 (upstream/main)
- Driver: `/darnit-comply` in Claude Code, the maintainer answering and confirming
- Audited commit at the end: 430888f9 (main after PR #1)
- Tracking: darnitdevorg/darnit#1089

## Result

| | PASS | FAIL | WARN | N/A | PENDING |
|---|---|---|---|---|---|
| Before (session's first audit) | 12 | 19 | 15 | 0 | 18 |
| After (final audit, main at 430888f9) | 33 | 1 | 14 | 3 | 13 |

By level at the end: L1 15 PASS of 24 (1 FAIL, 5 WARN, 2 PENDING, 1 N/A); L2 11 of 19; L3 7 of
21. No level is reached.

## Stalls

| # | Flow step | What happened | What the person had to do | Gap |
|---|---|---|---|---|
| 1 | 6 | Maintainers question asked to "accept the unconfirmed candidate shown above" without showing it | Infer the value from the agent's status line | #1094 |
| 2 | 9 | 16 PASS candidates confirmed one by one, four per question | Answer each | #1102 |
| 3 | 8 | Branch protection applied live as one change set before the PR merged: 1 required approval (one maintainer) and 5 required checks from workflows that never run on `pull_request` (one is the Pages deploy). PR #1 `BLOCKED` | Admin bypass merge (`gh pr merge 1 --admin --squash`) | #1093 |
| 4 | 8 | Nine documents the agent improved, judged and confirmed, left out of the PR | Commit and push them to `fix/compliance` by hand | #1095 |
| 5 | 10 | `.project/darnit.yaml` (confirmed context) left untracked; confirmations recorded as `confirmed_by: mlieberman` (local account); PASS confirmations only on this machine | Commit it by hand; others still see PENDING | #1092 |
| 6 | 6 | `has_releases` never asked, so DO-03.01 and DO-03.02 could not become N/A | None | #526 |
| 7 | 10 | `.project/project.yaml` written by darnit fails darnit's own validation ("missing required fields: repositories") | None | G8 (not filed) |

## Controls not PASS at the end

| Control | Level | Final status | Why | Gap |
|---|---|---|---|---|
| OSPS-AC-01.01 | 1 | FAIL | Organization does not require 2FA | #1098 |
| OSPS-AC-02.01 | 1 | WARN | API satisfies the requirement; step is evidence only | #1103 |
| OSPS-BR-01.03 | 1 | WARN | Manual only | #1090 |
| OSPS-BR-03.01 | 1 | WARN | API satisfies the requirement; step is evidence only | #1103 |
| OSPS-BR-03.02 | 1 | WARN | Pattern matched; evidence only | #1104 |
| OSPS-BR-07.01 | 1 | WARN | Pattern not found in `.gitignore` | #1103 |
| OSPS-DO-01.01 | 1 | PENDING | README is the stock scaffold; not judged | #662 |
| OSPS-VM-02.01 | 1 | PENDING | Placeholder contact (`test@example.com`, chosen for this run); judged not meeting | run setup |
| OSPS-BR-02.01 | 2 | WARN | No releases | #526 |
| OSPS-BR-04.01 | 2 | PENDING | No changelog | #1099 |
| OSPS-BR-05.01 | 2 | WARN | Pattern matched; evidence only | #1105 |
| OSPS-BR-06.01 | 2 | WARN | Pattern matched; evidence only (no releases) | #1104, #526 |
| OSPS-LE-01.01 | 2 | WARN | Pattern matched; evidence only | #508 |
| OSPS-QA-06.01 | 2 | WARN | Pattern matched; evidence only | #1105 |
| OSPS-SA-02.01 | 2 | PENDING | README is the stock scaffold | #662 |
| OSPS-VM-03.01 | 2 | PENDING | Private vulnerability reporting disabled; judged not meeting | #1098 |
| OSPS-BR-01.04 | 3 | WARN | Manual only | #1090 |
| OSPS-BR-02.02 | 3 | WARN | No releases | #526 |
| OSPS-BR-07.02 | 3 | PENDING | No secrets policy | #1099 |
| OSPS-DO-03.01 | 3 | PENDING | No releases; judged not meeting | #526 |
| OSPS-DO-03.02 | 3 | PENDING | No releases; judged not meeting | #526 |
| OSPS-GV-04.01 | 3 | PENDING | Generated governance doc has no review step; judged not meeting | #1100 |
| OSPS-QA-06.03 | 3 | PENDING | Generated testing policy is conditional; judged not meeting | #1100 |
| OSPS-VM-05.01 | 3 | PENDING | Thresholds written where the control does not read | #1100 |
| OSPS-VM-05.02 | 3 | PENDING | Same | #1100 |
| OSPS-VM-05.03 | 3 | WARN | Pattern matched; evidence only | #1103 |
| OSPS-VM-06.01 | 3 | PENDING | No SAST policy | #1099 |
| OSPS-VM-06.02 | 3 | WARN | No SAST workflow | #1099, #1103 |

## Gaps

- G1: A person cannot attest a control with no step able to conclude PASS | blocks: see #1091 | where: darnit framework | kind: spec change | known from spec: yes | deferred: no -> #1091
- G2: Confirmations live on the confirmer's machine | where: darnit framework | kind: spec change | known from spec: yes | deferred: no -> #1092
- G3: No advance acceptance of model judgments | where: darnit framework | kind: spec change | known from spec: yes | deferred: no -> #1102
- G4: Found file locations are never recorded | where: darnit framework | kind: spec change | known from spec: yes | deferred: no -> #1096
- G5: Required status checks that never run on pull requests | blocks: every merge | where: darnit-baseline | kind: bug | known from spec: yes | deferred: no -> #1093
- G6: Controls that need more than one maintainer | blocks: OSPS-QA-07.01 | where: darnit-baseline | kind: check | known from spec: yes | deferred: no; decided in this run: a single-writer project FAILs them, and remediation does not apply protection the sole writer cannot satisfy (whether to keep non-blocking protection is open) -> #1093
- G7: Platform changes go to the named repository even when origin differs | where: darnit framework | kind: bug | known from spec: no | deferred: no -> #1097
- G8: `.project/project.yaml` written by darnit is missing the required `repositories` field | where: darnit framework | kind: bug | known from spec: no | deferred: no -> not filed yet
- Others found in this run: #1094, #1095, #1098, #1099, #1100, #1101, #1103, #1104, #1105; existing #508, #526, #649, #662, #702.
