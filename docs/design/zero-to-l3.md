# Zero to Level 3: an end-to-end compliance run

DRAFT, 2026-12-12. Design for showing darnit take a real project from no compliance work to
OpenSSF Baseline Level 3, and for using that run to decide what darnit builds next.

## Why

darnit is changing quickly, and too much of the work is being done for its own sake rather
than toward a goal we can name. The goal is this: a person points darnit at a real project,
and darnit takes it to Level 3 (all 64 controls: 24 at L1, 19 at L2, 21 at L3), asking the
person only for what a person has to decide, and the result is true on GitHub.

The run is the yardstick. Work that moves the run closer to Level 3 goes ahead; work that
does not, waits. The gaps come from running it, not from guessing.

The longer-term goal is to keep iterating on darnit as a framework and on darnit-baseline as
its key supported plugin. Every gap the run finds is recorded as belonging to one of them (or
to the skills or the run setup), so the work improves the right layer.

The run must also leave behind a real architecture: a written description of the whole flow
as darnit implements it, kept current as gaps are fixed. That document is a deliverable, not
a by-product.

## Where darnit is today

The recorded no-model replay of wtf-frontend from its pre-compliance commit
(`scripts/comply_replay_expected.json`, darnit 32262852) ends with 7 of 64 controls PASS after
remediation (6 at L1, none at L2, 1 at L3), 26 PENDING, 18 ERROR, 10 WARN, 3 N/A. The replay
has no model and no platform token, so most ERRORs are platform reads and most PENDINGs are
model judgments or confirmations. It is a floor, not a measurement of the full flow. Nobody
has measured the full flow with the model against a real repository.

## Goals

- A run, driven through the product surface (the `/darnit-comply` skill and the MCP tools),
  that takes a fresh copy of a real project on GitHub from its pre-compliance commit to
  Level 3, with real pull requests merged and real platform settings applied.
- A gap log: every place the run stalls, and every control that does not reach PASS, with
  the reason. The log orders darnit's work.
- An architecture document for the flow below, updated with each gap fixed.
- Later, a repeatable automated version of the run (the answers file plus advance
  acceptance, below), usable as a demo and as a regression test.

## Non-goals

- Changing the Baseline controls or what they require.
- Making the CLI the product. `darnit audit` and `darnit run` remain scaffolding.
- Running against any project's real repository. The run uses copies only.
- Automating confirmation of facts only a person knows (maintainers, security contact,
  the right remote). That is a separate ticket (below), not part of this work.

## Anti-goals (a failure even if the run reaches Level 3)

- Level 3 reached by loosening a rule silently, or by a result that claims verification
  that did not happen.
- A model producing a PASS on its own authority.
- A manual step the person had to do that the run does not show.
- A step that only works because the operator knew to do something darnit did not tell
  them.

## Constraints

- darnit's conservative principles (CLAUDE.md, framework-design.md sections 3.0.1-3.0.2,
  7.4-7.11, 14, 15) hold unless this design changes them explicitly, as for advance
  acceptance below.
- A change a second component could observe (reports, attestations, MCP tool contracts,
  `.project/` contents) is a spec change: framework-design.md changes first.
- Platform writes happen only in the test organization.
- No secrets in any repository. Tokens come from the environment.

## Approaches considered

- **A. Run first, then fix what breaks (chosen).** Build only the setup, run the flow with
  the model and a person, log every stall, fix gaps in order of how far each moves the run.
  Gaps already known (below) are designed now.
- **B. Design the whole flow, then build it.** Rejected as the order of work, because it
  builds before measuring. Kept as an output: the architecture document is B, written from
  what A finds.
- **C. Extend `scripts/comply_replay.py` to a real repository and a model.** Rejected as the
  first step because it skips the person-facing flow, which is the product. It becomes the
  repeatable version once A works.

## The flow

The flow the run exercises. Each step notes what exists today.

1. **Start.** The person runs `/darnit-comply` (or the harness). Exists.
2. **Gather what the audit needs.** Repository identity, platform, remote. Exists, with
   known identity issues (the remote parser, GHSA-5wjm, tracked separately).
3. **Check.** The sieve runs each control in order: recorded location from `.project/`,
   defaults, patterns, model judgment, manual. Exists.
4. **Report.** Exists.
5. **Record what the audit learned.** Gap: see "Recording what darnit finds".
6. **Deeper analysis.** Model judgments of documents, collection of project data. Exists
   (`get_judgment_requests`, `get_pending_data`).
7. **Record again.** Same gap as step 5.
8. **Remediate.** Preview, approval by digest, apply, re-check. Exists. Decisions the person
   must make are asked.
9. **Verify.** A person confirms model judgments. Exists per control; advance acceptance is
   new (below).
10. **Record the result.** For example, SECURITY.md now exists and here is where it lives.
    Partly exists: an applied remediation can record the location of a file it created
    (`project_reference`, section 7.9).

## Decided: advance acceptance of model judgments

The rule stays: by default darnit never lets a model approve anything, and much of Baseline
should be attested by a person. A person can opt in, in advance, to accepting whatever the
model judges good. That is a person's decision, the same as confirming afterwards. It is never
the default. Its purposes are automated tests and demos, and people who knowingly choose to
accept the model's judgment; in general it is not good practice, and the person choosing it
owns that choice.

- **Scope.** Every model judgment that a document meets a requirement, including documents
  darnit's remediation wrote or the agent edited in the same run. The person has said they
  accept what the model says is good. Not values for user-judgment keys (maintainers,
  security contact, the remote): those still need a person per value (see the ticket below).
- **Where.** Operator configuration only, never the repository, so a project cannot
  pre-accept its own judgments. Designer's call: it applies to the repositories the operator
  configuration names (for example the trusted list), so one setting does not silently cover
  every project the person audits.
- **Recorded as a person's decision.** Each result accepted this way records who gave the
  standing acceptance, the configuration it came from (source and digest), and the judgment
  it accepted. Reports and attestations label it as accepted in advance by that person, not
  as verified or reviewed.
- **Fresh judgments only.** When evidence changes, the model judges again and the standing
  acceptance applies to the new judgment. No old judgment carries forward.
- **Later.** This should become more configurable (for example by control or by domain).
  Not now.

This changes framework-design.md (3.0.1-3.0.2 and the attestation predicate), so that is
updated first.

## Decided: controls only a person can verify today

About a dozen controls that apply to wtf-frontend have no step that can conclude PASS: their
steps are `manual` (always WARN) or file and pattern checks whose ceiling is FAIL. Examples:
OSPS-AC-02.01, BR-01.03, BR-03.01 (L1); BR-05.01, LE-01.01, QA-06.01 (L2); BR-01.04, VM-05.03,
VM-06.02 (L3). Today nothing lets a person confirm them, so the run cannot pass Level 1.

- **To start: a person attests.** A person confirms such a control with a reason, recorded
  like any confirmation (who, when, basis), labelled as attested, and lapsing when the
  evidence it was given against changes.
- **Eventually: real checks.** Replace attestation with checks that can conclude PASS, control
  by control, in the order the gap log ranks them. First candidate: the controls about
  untrusted input in CI, using zizmor's template-injection audit (darnit already runs zizmor
  for workflow controls). Another: VM-05.03 from a dependency-scanning configuration.

## Decided: confirmations live in `.project/`

For Level 3 to be true for anyone who audits the repository (CI, another maintainer, a reader
of the attestation), confirmations live in the repository, in `.project/`, not on the
confirmer's machine (today's section 15.9 behavior). A confirmation says "I approved this
content". While the content is unchanged it stays accepted deterministically, with no model.
When the content changes it is checked again, and it is rejected only when the content clearly
contradicts the requirement (the existing `contradicted` handling, section 14.3). Confirmations
arrive in the repository by pull request, so the maintainer merging it is the review. This
changes sections 7.5, 14.2-14.3, and 15.9, which are updated first.

## Decided: recording what darnit finds

Once darnit knows where something is, later runs should find it there deterministically,
without defaults or a model. If it moves and `.project/project.yaml` is not updated, the
check misses the recorded location, falls back to defaults, then to the model, finds it, and
the new location is recorded.

What exists: 17 controls have a locator (`locator.project_path`). The audit checks the
recorded location first and, when a file is found elsewhere, computes the update and reports
it as `proposed_project_update` (section 11.2). Nothing applies it: no tool or skill step
writes it, so darnit never learns. Whether a model judgment can report where it found a file
is not yet checked and is likely a second gap.

Proposal (to be settled in the spec change): proposed location updates join the remediation
plan as ordinary previewed changes, approved by digest with the rest, so recording a location
goes through the same writer, preview, and manifest as every other write. A location is a
measured fact, not a user-judgment value, so it is not a confirmation of context.

## Decided: the run

- **A real remote.** Each run creates a new repository in a dedicated test organization from
  the project's pre-compliance commit, named with a timestamp so every run starts from zero.
  Real pull requests are merged and real settings applied there.
- **Test organization.** Some controls only mean something at organization level (requiring
  multi-factor authentication for members, OSPS-AC-01.01).
- **One maintainer.** Automate everything that makes sense for a single maintainer. darnit
  counts the people with write access or above (collaborators with push, maintain, or admin,
  including through teams). When there is only one, controls that need more than one person
  (required approvals, OSPS-QA-07.01, and any others the run finds) FAIL with that reason; they
  are not N/A. Remediation does not apply branch protection the sole writer cannot satisfy (no
  required approvals) and still applies protection that does not block them (no force-push, no
  deletion, changes through a PR with zero approvals). Decided 2026-12-12 after run 1
  (darnitdevorg/darnit#1093).
- **Projects, in order.** First wtf-frontend (pre-compliance commit 939e838, recorded
  answers), to get the flow working end to end. Its lack of compiled assets, subprojects, and
  release artifacts makes several L3 controls not applicable, so it understates Level 3.
  Second, a project that publishes releases, to exercise the release, SBOM, and signing
  controls.
- **Driver.** The first run is interactive: `/darnit-comply` with the model, and the person
  (the maintainer) answering and confirming. The automated version comes after.
- **Answers describe the copy (designer's call).** The person answers what is true of the
  copy in the test organization, not the original project: a security contact that reaches
  them, and required status checks that actually run in the copy. The recorded wtf-frontend
  answers (`scripts/comply_replay.toml`) name `DCO` and `Kusari Inspector`, which come from
  apps a fresh organization does not have; requiring checks that never report would block
  every pull request. The setup writes a copy-specific answers file for the automated run.

## Ticket to file (separately)

Advance acceptance for facts, for tests and automated demos. Most people would not use it.
Notes for the ticket: the `darnit harness --answers` file is already a person's decision made
in advance; the gap is that only the harness reads it, not the MCP and skill flow. Future work:
checks good enough to know a fact for certain (these are the maintainers, this is the
correct remote). Wording shown to the maintainer before it is filed.

## Deliverables

1. The setup: a script that creates the run repository in the test organization from a
   pinned commit, plus the operator configuration and accounts it needs.
2. The first interactive run on wtf-frontend, and its gap log.
3. Spec changes, then implementation, for: person attestation of controls with no PASS
   path; confirmations in `.project/`; advance acceptance; recording locations. Person
   attestation comes first, since without it the run cannot pass Level 1.
4. Fixes for the gaps the log ranks highest, each a spec change first where it is one.
5. The architecture document for the flow, updated with each gap fixed.
6. The second project, then the automated run.

## Left to the builder

- The test organization's name (the maintainer creates it).
- The setup script's details.
- The gap log's format, and how gaps become issues (filing needs the maintainer's approval).
- Where the architecture document lives (a new section of framework-design.md or its own file
  under `docs/architecture/`).
- The choice of the second project.
