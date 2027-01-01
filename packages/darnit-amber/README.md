# darnit-amber

Scientific reproducibility for darnit. Two parts:

- **`darnit-amber`**, a command that records an experiment's run, verifies it, reruns it, and describes it for a paper.
- **The `amber` framework** for `darnit audit`, whose checks read a repository, including the runs it records.

## Record, verify, rerun, describe

Requirements: git, [Witness](https://github.com/in-toto/witness) on `PATH`, and Docker or Podman to rerun in an image.

```
darnit-amber run --results results/ -- python train.py               # clean git checkout, URL, or archive (.zip/.tar.gz)
darnit-amber verify --pubkey researcher.pub               # check the newest run (or --identity/--issuer)
darnit-amber rerun --pubkey researcher.pub                # verify it, run it again, compare
darnit-amber describe --write                             # the paragraph a paper needs, from the record
```

**`run`** _(Linux support only for now)_

- Clones the checkout (only committed changes are used) or safely unpacks an archive artifact (`.zip`, `.tar.gz`, `.tgz`, `.tar.bz2`, `.tbz2`, `.tar.xz`, `.txz`, `.tar`) and records its `sha256` subject digest.
- Runs the experiment under `witness` in order to record:
    - the command used to run this experiment along with its exit code.
    - the files that are opened by the experiment. This allows us to understand what implicit dependencies
      are required in order to run a given experiment.
    - each opened file gets mapped to a _source_ which stores information about how to recreate this file in
      a fresh environment.
- Signs `amber.intoto.json` and `witness.intoto.json` in-toto attestations that record this information. These
  along with the results and outputs get bundled into the `--output` directory.

**`verify`** checks a `run` to ensure the following:

- its id is the digest of its statement;
- the statement and Witness's attestation agree on the command, exit code and results;
- the copies of the results are those results;
- the lock matches the trace;
- the signature is valid.

It prints each check and exits 0 only when all pass.

**`rerun`**

1. Verifies the run against the signer you name (it never runs anything from a run that does not verify).
2. Shows the command and asks before running it. `--yes` skips the question, and is needed when stdin is not a terminal. It asks in an image too: there the command still runs with the checkout mounted and with network access, and building the image runs its install steps.
3. Rebuilds the run's environment as a Docker image from the lock and runs the same command inside it at the same commit (or matching archive SHA-256). `--host-environment` runs it on this machine instead, as you. Only a run on Debian or Ubuntu can be rebuilt as an image for now; for another distribution, `--host-environment` is the only way.
4. Compares the results and the exit code.
5. Opens a shell where it ran (`--no-shell` to skip). `--sign` also records the rerun as a signed run of its own.

| grade                      | meaning                                                  |
| -------------------------- | -------------------------------------------------------- |
| `drift`                    | a result changed, or the command exited differently      |
| `same_environment`         | results identical, same packages and files               |
| `different_environment`    | results identical, environment differs (see result.json) |
| `environment_not_compared` | results identical, no lock to compare                    |

"Results identical" includes the exit code: a rerun that writes the same files but exits 1 where the run exited 0 is drift. `result.json` lists why under `drift`, one line per difference (`results/out.txt: changed`, `results/out.txt: missing`, `exit code: 1 (first run: 0)`); an empty list means it reproduced.

A Dockerfile is built only from a lock whose values are plain: the distribution, version, architecture, package names and versions, paths and variable names are each checked against a strict pattern, and a lock with any other value is refused.

It exits 2 on drift.

**`describe`** writes what a paper needs about a run, from its record alone: the artifact and its digest, the command and the image it ran in, the operating system, runtimes and package versions from the lock, the result files with their digests, the signer, and the command that repeats the run. It prints a short "Artifact and reproduction" block in Markdown (`--json` prints the same facts as `paper.json`); `--write` also stores both as `paper.md` and `paper.json` in the run's directory. Nothing is inferred: what the record does not hold (hardware, for one) is listed as not recorded. It does not verify the run; `verify` does.

With `--paper paper.pdf` (or just `--paper` to find `paper.pdf`, `main.tex`, `paper.md` next to the bundle) it also writes `.amber/paper.txt`: the paper's setup, evaluation and results sections and the sentences that name hardware, software versions, datasets or numbers, under the 10,000 characters one model consultation reads. That file is what control RE-02.04 gives a model. Run `darnit harness <checkout> -f amber --format json --output report.json`, then `describe --paper paper.pdf --report report.json`: the sentences the model cited verbatim from the excerpt are kept as `paper.statements` next to the run's record. Nothing from the paper is paraphrased; a citation that is not in the text is rejected by the harness, not kept.

## Signing

By default a run is signed **keyless** with [Sigstore](https://www.sigstore.dev/). After the experiment finishes you sign in (a browser link, or automatically in CI), and the run is signed as that identity. There is no key to keep.

**Keyless signing publishes who you are.** The signing certificate names the identity you signed in with (your email address, for a personal login), and the signature and certificate are recorded in [Rekor](https://docs.sigstore.dev/logging/overview/), a public transparency log. Entries in it cannot be edited or removed. If you do not want your email address in a public log, sign with a key.

`--key key.pem` signs with your own key instead, and publishes nothing but a hash to the timestamp authority. It is also the only way to sign on a machine without a browser (outside CI). The bundle then carries `key.pub`, and every signature gets an RFC 3161 timestamp, which `verify` requires.

`verify` and `rerun` require the signer you expect, as the researcher gave it to you:

```
darnit-amber verify --identity researcher@uni.edu --issuer https://github.com/login/oauth
darnit-amber verify --pubkey researcher.pub
```

A run names its own signer, and a bundle carries its own `key.pub`, but anyone can make a bundle that names their own key. Checking a run against that shows only that it was not changed, not who made it, so neither is ever used as the expectation.

## The bundle

`.amber/` in the experiment's checkout by default (`--output` picks another place):

```
.amber/
  key.pub                       only for runs signed with --key
  runs/<id>/
    amber.sigstore.json         the statement, signed keyless (or amber.intoto.json, signed with a key)
    witness.intoto.json         Witness's attestation
    outputs/<path>              copies of the results
    paper.md, paper.json        what a paper needs about the run (`describe --write`)
  paper.txt                     the paper's setup and results text, for RE-02.04 (`describe --paper`)
  reruns/<time>-<id>/           each rerun: its own runs/, the checkout it ran in, Dockerfile,
                                commands.log, result.json
```

The run id is the sha256 of the statement. The statement holds the repository and commit, the command, exit code, result digests, the environment lock, the signer, and the digest of Witness's attestation.

Witness records the command's stdout, so an experiment that prints a secret stores it.

## Audit: `darnit audit -f amber`

The audit only reads the repository; it never runs the experiment.

| control  | level | checks                                                               |
| -------- | ----- | -------------------------------------------------------------------- |
| RE-01.01 | 1     | dependencies are pinned (lock files)                                 |
| RE-01.02 | 1     | a build environment is declared (Dockerfile, Nix flake, ...)         |
| RE-02.01 | 2     | no network fetches while building, from a verified run's trace or CI |
| RE-02.02 | 2     | provenance exists                                                    |
| RE-02.03 | 2     | a run of the audited commit is in `.amber/`, verifies, and exited 0  |
| RE-02.04 | 2     | the paper states the setup, procedure and results (`.amber/paper.txt`, a model judgment) |
| RE-03.01 | 3     | the build is bit-for-bit reproducible                                |

RE-02.03 passes only for a signer the operator trusts. The `repro_run_verified` step's settings list them: `trusted_keys` (key fingerprints) or `trusted_identities` (`[identity, issuer]` pairs). Without one, the control is inconclusive. A run of the commit that does not verify fails it.

The other checks read text and files: a signal can show a requirement is unmet, but a mention cannot show it is met. So they can conclude only FAIL. A PASS from them is evidence, and the control goes on to review.
