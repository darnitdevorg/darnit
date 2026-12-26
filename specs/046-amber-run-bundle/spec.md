# Feature Specification: Amber Runs

**Feature Branch**: `amber-run-bundle` (PR #678) · **Created**: 2026-11-04 · **Revised**: 2026-11-25 · **Status**: Draft

**Input**: darnit issue #677.

## Background

A reviewer of a paper's experiment wants to know what was run, what came out, and whether running it again gives the same result.

- `darnit-amber run -- <command>` runs the command under Witness, in a fresh clone of the commit, and stores a signed record of it in `.amber/`.
- `darnit-amber verify` checks that a record was not changed and who signed it.
- `darnit-amber rerun` verifies a record, rebuilds the environment it ran in, runs the command again, and compares the results.
- `darnit audit -f amber` reports whether the audited commit has a verified run by a trusted signer (RE-02.03).

## Clarifications

### Session 2026-11-04

- Q: What does the researcher sign? -> A: The statement itself. The Witness envelopes attest the steps; the predicate (claims, verdict, audit results, environment, signer) is derived by darnit and was unsigned. The statement is now signed as a DSSE envelope by the same signer, with the same timestamp authority, and `verify` requires the signed payload to be byte-identical to the statement the id hashes (FR-001).
- Q: Where is a claim measured from? -> A: Only from bytes the experiment produced, as Witness hashed them. A file in the checkout that Witness did not record as a product is not an output, whatever it contains (FR-004).
- Q: What does `verify` establish about the signer? -> A: That the key the verifier named (`--pubkey`) is the key the statement names and the one every signature verifies with. A signature nobody checked never counts as verified, as `cosign verify` behaves (FR-008). Who holds the key (a Sigstore identity) and whether the bundle is in a public log are follow-up PRs on this one.
- Q: Does a failed experiment get a bundle? -> A: Yes. Witness writes no attestation for a command that exits non-zero, so the command runs in a wrapper that records its exit status and exits 0; the recorded status is in the signed statement, and `verify` recomputes the wrapper from the recorded command (FR-012).
- Q: What of the host does the bundle record? -> A: An allowlist of variables that decide how code runs. Witness's environment attestor is not used: it records the host name, the user name and every variable a blocklist does not know (FR-010).
- Q: Does `rerun` run anything from an unverified bundle? -> A: No. It verifies first, shows the command, and runs it only with consent, because until the container step lands the command runs on the host as the user (FR-014).

### Session 2026-11-11

- Q: Who signs a derived bundle, and how does a verifier name two signers? -> A: The run's signer stands behind the Witness envelopes and the statement of an original bundle; the claimer stands behind the statement of a bundle `claim` derived. `verify` takes a key for each: `--pubkey` for the run's signer, `--claimer-pubkey` for the claimer, falling back to the run's expectation when none is given (the researcher claiming their own run). Each claim records `signed_by` (FR-018).
- Q: What does a bundle record of where the researcher works? -> A: Nothing. Path variables in the allowlist are rewritten relative to the checkout (`$CHECKOUT/...`) or the home directory (`$HOME/...`); a local artifact without a remote is named `local/<directory name>`, so `rerun` of such a bundle needs `--artifact` (FR-010).
- Q: Which files can the experiment read? -> A: Only what the commit contains. Untracked files make a checkout dirty; a clean checkout, and any run at a named commit, is executed from a fresh clone, where files git ignores do not exist (FR-011).
- Q: Which parts of the predicate did Witness see? -> A: The predicate says so itself, under `provenance`: `observed` lists exactly what `verify` checks against a Witness envelope (the audit's command, exit code, report and results; the experiment's command, exit status, outputs and products; the envelope digests); `self_reported` lists what darnit-amber wrote down on its own (`started_at`, `environment`, which also carries `recorded_by`, `signing`, `entry`, `claims`, `verdict`) (FR-019).
- Q: How can the exit status and the audit report be Witness-observed when Witness refuses a failing command? -> A: Both are written inside the checkout, under `.amber/`, where Witness's product attestor hashes them; darnit stores both as blobs and `verify` reads them back against those digests and recomputes `exit_code` and `audit.results` from them. `.amber/` is removed after each step, so nothing is left in the checkout, in-place `--allow-dirty` runs included (FR-012).

### Session 2026-11-25

This session revises the design; "Requirements" below is the current design. Still hold: on 2026-11-04, only a verified run is rerun; on 2026-11-11, the command reads only what the commit contains. Everything else above is superseded: claims are removed, the audit no longer runs inside `run`, and signing and the environment work as below.

- Q: Who signs? -> A: The researcher's Sigstore identity, after the experiment (keyless). Most researchers will not manage a key pair. `--key` signs with a key instead.
- Q: How is the environment recorded? -> A: On Linux, Witness traces every file the command opens. Those become a lock: package versions (dpkg, Python, pip), and files no package accounts for, by digest.
- Q: Where does a rerun run? -> A: In an image built from the lock, or with `--host-environment` on this machine. It runs under Witness too; `--sign` records it as a signed run of its own.
- Q: Is a failing run recorded? -> A: Only with `--record-failure`. A failure is usually a mistake (a wrong path), not a result worth signing.
- Q: Does a rerun ask before running? -> A: Only with `--host-environment`, where it runs on this machine as the user.
- Q: Can a model fill in files no package accounts for? -> A: Planned, not built (`resolve.py` is a stub).

### Session 2026-12-06

Review of 2026-11-27 (rerun of a downloaded artifact, self-verification, exit code). These supersede the answers above where they differ.

- Q: Does a rerun ask before running in an image? -> A: Yes, like `--host-environment`. In an image the command still runs with the checkout mounted and with network access, and building the image runs the lock's install steps; the run may be signed by anyone. `--yes` is needed when stdin is not a terminal (FR-003). Supersedes "Only with `--host-environment`".
- Q: Whom do `verify` and `rerun` check a run against when no signer is given? -> A: No one: they refuse. A bundle names its own signer and carries its own `key.pub`, and anyone can make one that names their own key, so checking a run against itself proves nothing about who made it. `--pubkey`, or `--identity` and `--issuer`, are required (FR-002).
- Q: Is the exit code part of the result? -> A: Yes. A rerun that writes the same outputs but exits differently is `drift` (FR-005).
- Q: What is a local checkout without a remote named? -> A: `local`. The subject's digest is the commit; the directory's name said where the researcher keeps it. Supersedes `local/<directory name>` (FR-010). Older runs named `local/<dir>` are still read as local.
- Q: Does a rerun run git commands in the source it was given? -> A: Only clone and checkout. A downloaded artifact (a tarball, a Zenodo upload) carries its own `.git/config`, and `git status` runs its `core.fsmonitor` command on the host. With a commit to check out, the clean-checkout check, which needs `git status`, is not needed and is not run (FR-006).
- Q: Can statement values reach the Dockerfile as they are? -> A: No. Each value the Dockerfile takes from a lock (distribution, version, architecture, package names and versions, paths, variable names) must match a strict pattern, or the lock is refused (FR-007).
- Q: Does keyless stay the default? -> A: Yes; it is the right default for a researcher publishing a result. The README and the login prompt say that the certificate names the signer's email address and is recorded in Rekor, a public log whose entries cannot be edited, and that `--key` avoids this and is the only way on a machine without a browser.

### Session 2026-12-08

Review of 2026-12-08 (Marco's items 6-8 of 2026-11-27).

- Q: Can a run be made without a timestamp? -> A: No. `--no-timestamp` is removed: a run signed with a key and no timestamp never verifies, so it could not be rerun either (FR-008).
- Q: Which distributions can a rerun rebuild as an image? -> A: Debian and Ubuntu, whose packages the dpkg resolver names. Another distribution's packages stay unresolved and its base image may not exist (`rhel:10.3`), so `dockerfile` refuses it and `--host-environment` is the way to rerun (FR-009).
- Q: Does the lock keep files the run itself wrote (a pip cache, /tmp)? -> A: Yes, for now; two runs on the same machine can then grade `different_environment`. Dropping files first written during the trace is a follow-up.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Record and verify a run (Priority: P1)

A researcher runs `darnit-amber run --results results/ -- python train.py` and signs in to Sigstore. A reviewer runs `darnit-amber verify --identity <researcher> --issuer <issuer>`.

**Acceptance**: verify passes; after any change to the record, or with another signer named, it fails.

### User Story 2 - Rerun a run (Priority: P2)

The reviewer runs `darnit-amber rerun --pubkey <researcher's key>` (or `--identity` and `--issuer`).

**Acceptance**: the rerun runs only after the run verifies for the signer the reviewer names and the reviewer agrees, in an image or on this machine, and reports whether the results or the exit code changed and whether the environment differed.

### User Story 3 - Audit a commit (Priority: P3)

An operator who trusts the researcher's identity runs `darnit audit -f amber`.

**Acceptance**: RE-02.03 passes for a verified run of the audited commit that exited 0.

### Edge Cases

- A failing experiment is not recorded unless `--record-failure`; then it is, with its exit code.
- A checkout with uncommitted changes or untracked files is refused.
- A run with no lock (not Linux, or `--no-trace`) can only be rerun with `--host-environment`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `run` MUST record the repository and commit (or archive artifact and `sha256` digest), the command, its exit code, the digests and copies of the `--results` files, and the environment lock, and MUST NOT record credentials in URLs.
- **FR-002**: `verify` MUST pass only when the record agrees with Witness's attestation, the stored copies match their digests, and the signature verifies for the signer the verifier names. `verify` and `rerun` MUST refuse when the verifier names no signer; they MUST NOT fall back to the signer the run names or the bundle's `key.pub`.
- **FR-003**: `rerun` MUST NOT run anything from a run that does not verify, nor run or build anything, in an image or on this machine, without consent.
- **FR-004**: RE-02.03 MUST fail if a run of the audited commit does not verify, MUST pass only for a verified run that exited 0 by a trusted key or identity, and is inconclusive otherwise.
- **FR-005**: A rerun MUST grade `drift` when an output changed or the command's exit code differs from the run's.
- **FR-006**: A rerun MUST NOT run `git status` (or any command that runs repository-configured hooks such as `core.fsmonitor`) in the source it is given.
- **FR-007**: `dockerfile` MUST refuse a lock with a value outside its strict pattern, rather than escape it.
- **FR-008**: Every signature `run` makes with a key MUST carry an RFC 3161 timestamp; the CLI MUST NOT offer to omit it.
- **FR-009**: `dockerfile` MUST refuse a lock whose distribution is not one a resolver covers (Debian, Ubuntu).
- **FR-010**: A run of a checkout or local archive without a remote MUST be named `local`, with no part of its path.

### Key Entities

- **Run**: the signed statement, Witness's attestation, and copies of the results, in `.amber/runs/<id>/`; the id is the statement's sha256.
- **Environment lock**: package versions (dpkg, Python, pip) and, for files no package accounts for, their digests.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A changed record never verifies (`tests/darnit_amber/test_amber_runs.py`).
- **SC-002**: A rerun of an unchanged experiment reports identical results (`test_amber_runs.py`).
- **SC-003**: A lock renders to a Dockerfile that installs the locked versions, and a lock whose values would add instructions is refused, as is a distribution other than Debian or Ubuntu (`test_envlock.py`).
- **SC-004**: A rerun that exits differently with identical outputs is drift; `verify` without a named signer refuses; a rerun of a local source with a planted `core.fsmonitor` does not run it (`test_amber_runs.py`).

## Assumptions

- Witness is on `PATH`; tracing works only on Linux; rerunning in an image needs Docker or Podman.
- Out of scope: paper claims; filling in unresolved files with a model; other package managers; publishing runs to a store (darnit's `AttestationStore` is write-only, #823); one signer for both plugins (#631); an operator-wide list of trusted signers (#822); a framework approval gate for running project code (#824).
- In scope from darnit: `verify` is also an MCP tool (`verify_amber_run` in `amber.toml`, registered by `register_handlers()`), read-only, with the same required signer.
