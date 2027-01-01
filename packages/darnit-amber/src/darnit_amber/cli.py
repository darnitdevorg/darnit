"""Console script ``darnit-amber``: run, verify, rerun."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from darnit.core.executables import ExecutableNotFoundError, harden_windows_program_search, program_argv

from .describe import DESCRIPTOR_FILE, PARAGRAPH_FILE, describe
from .environment import docker_run
from .rerun import rerun, verify
from .run import _is_archive, _is_url, run
from .utils import DEFAULT_BUNDLE, PUBLIC_KEY_FILE, TSA_URL, RunError, newest_run, read_run


def _consent(yes: bool) -> Callable[[str, str | None], bool]:
    """
    Ask before a rerun executes the experiment or builds the docker container for it. On stdin being a terminal,
    it prompts a question, which can be overridden using --yes.
    """

    def ask(command: str, recipe: str | None) -> bool:
        if recipe:
            base = next((line.split()[-1] for line in recipe.splitlines() if line.startswith("FROM ")), "")
            print(
                f"amber: `{command}` will run in an image of the run's environment ({base.split('/')[-1]}),"
                " with the checkout mounted and network access; building the image runs its install steps",
                file=sys.stderr,
            )
        else:
            print(f"amber: `{command}` will run on this machine outside any container", file=sys.stderr)
        if yes:
            return True
        if not sys.stdin.isatty():
            print("amber: pass --yes to confirm (stdin is not a terminal)", file=sys.stderr)
            return False
        print("run it? [y/N] ", end="", file=sys.stderr, flush=True)
        return sys.stdin.readline().strip().lower() in ("y", "yes")

    return ask


def _expected_signer(a: argparse.Namespace, run_id: str) -> dict[str, Any]:
    """
    Defines who must sign the run, either --pubkey or (--identity & --issuer).
    """
    if a.pubkey is not None and (a.identity is not None or a.issuer is not None):
        raise RunError("pass either --pubkey or --identity and --issuer, not both")
    if a.pubkey is not None:
        return {"pubkey": a.pubkey}
    if a.identity is not None or a.issuer is not None:
        if not a.identity or not a.issuer:
            raise RunError("pass both --identity and --issuer for keyless verification")
        return {"identity": a.identity, "issuer": a.issuer}

    signing = read_run(a.bundle, run_id)[0]["predicate"]["signing"]
    if signing.get("method") == "sigstore":
        raise RunError(
            f"the run is signed keyless and names {signing.get('identity')} ({signing.get('issuer')});"
            " pass --identity and --issuer for the signer you expect, as the researcher told you"
        )
    raise RunError(
        f"the run is signed with a key ({signing.get('key_fingerprint')}); pass --pubkey with the"
        f" researcher's public key, obtained from them (the bundle's own {PUBLIC_KEY_FILE} proves nothing)"
    )


def _command_string(argv: list[str]) -> str:
    """Format the command after `--` for `experiment_argv`, unwrapping a bare `sh -c <cmd>`."""
    if len(argv) == 3 and argv[0] == "sh" and argv[1] == "-c":
        return argv[2]
    return shlex.join(argv)


def main(argv: list[str] | None = None) -> int:
    # Backstop only (Windows): programs are resolved by darnit.core.executables.
    harden_windows_program_search()

    # Define CLI arguments and options for commands and subcommand
    p = argparse.ArgumentParser(prog="darnit-amber", description="record, verify, rerun and describe experiments")

    sub = p.add_subparsers(dest="cmd", required=True)

    run_args = sub.add_parser(
        "run", help="run an experiment under Witness and record it: darnit-amber run [source] -- command"
    )
    run_args.add_argument(
        "source",
        nargs="?",
        default=".",
        help="the experiment: a clean git checkout, archive (.zip/.tar.gz), or URL (default: .)",
    )
    run_args.add_argument(
        "--results",
        action="append",
        metavar="PATH",
        help="a file or directory the command writes that holds its results: recorded, copied, compared (repeatable)",
    )
    run_args.add_argument(
        "--output",
        type=Path,
        help="the bundle to record into (default: .amber inside/beside local source, or ./.amber for URLs)",
    )
    run_args.add_argument("--no-trace", action="store_true", help="do not trace, so record no environment lock")
    run_args.add_argument(
        "--record-failure", action="store_true", help="record the run even if the command fails (exits non-zero)"
    )

    verify_args = sub.add_parser("verify", help="check a recorded run: id, signatures, timestamps, results, lock")

    rerun_args = sub.add_parser(
        "rerun", help="verify a recorded run, run it again in its rebuilt environment, open a shell there"
    )
    rerun_args.add_argument("--yes", action="store_true", help="run the command without asking")
    rerun_args.add_argument(
        "--sign", action="store_true", help="record the rerun as a signed run (keyless, or with --key)"
    )
    rerun_args.add_argument("--no-shell", action="store_true", help="do not open a shell afterwards")
    rerun_args.add_argument("--host-environment", action="store_true", help="run in this machine's environment, traced")
    rerun_args.add_argument("--source", help="the experiment's source (default: bundle parent dir for git checkouts)")

    describe_args = sub.add_parser(
        "describe", help="write what a paper needs about a run, from its record: environment, command, results"
    )
    describe_args.add_argument(
        "--json", action="store_true", help="print the descriptor (paper.json) instead of the paragraph"
    )
    describe_args.add_argument(
        "--write", action="store_true", help=f"also store {PARAGRAPH_FILE} and {DESCRIPTOR_FILE} in the run's directory"
    )
    describe_args.add_argument(
        "--paper",
        nargs="?",
        const=".",
        type=Path,
        help="the paper (.pdf, .tex, .md); writes its setup and results text to <bundle>/paper.txt for RE-02.04"
        " (no value: find it next to the bundle)",
    )
    describe_args.add_argument(
        "--report", type=Path, help="a `darnit harness -f amber --format json` report: keep what the model cited"
    )

    for q in (verify_args, rerun_args, describe_args):
        q.add_argument("run_id", nargs="?", help="the run (default: the bundle's newest)")
        q.add_argument("--bundle", type=Path, default=Path(DEFAULT_BUNDLE), help="the bundle (default: ./.amber)")
    for q in (verify_args, rerun_args):
        q.add_argument("--identity", help="keyless runs (required): who must have signed it, e.g. an email")
        q.add_argument(
            "--issuer", help="keyless runs (required): the login's issuer, e.g. https://github.com/login/oauth"
        )
        q.add_argument("--pubkey", type=Path, help="runs signed with a key (required): the researcher's public key")

    for q in (run_args, rerun_args):
        q.add_argument(
            "--key", type=Path, help="sign with this key (PEM) instead of keyless, as you sign in to Sigstore"
        )  # on rerun, only with --sign

    argv = sys.argv[1:] if argv is None else list(argv)
    command = argv[argv.index("--") + 1 :] if "--" in argv else []
    a = p.parse_args(argv[: len(argv) - len(command) - 1] if command else argv)
    tsa = TSA_URL  # every signature with a key is timestamped: verify requires it

    # Run, Verify, or Rerun
    result = {}
    try:
        if a.cmd == "run":
            if not command:
                raise RunError("nothing to run: give the command after --")
            local = not _is_url(a.source)
            source_path = Path(a.source)
            if a.output:
                bundle = a.output
            elif local and not source_path.is_dir() and _is_archive(a.source):
                bundle = source_path.parent / DEFAULT_BUNDLE
            elif local:
                bundle = source_path / DEFAULT_BUNDLE
            else:
                bundle = Path(DEFAULT_BUNDLE)
            recorded = run(
                a.source,
                a.key,
                _command_string(command),
                bundle,
                results=a.results,
                tsa=tsa,
                trace=False if a.no_trace else None,
                record_failure=a.record_failure,
            )
            outputs = recorded["statement"]["predicate"]["outputs"]

            if outputs:
                results = f"{len(outputs)} result file(s)"
            else:
                results = "bundle contains no result files. use --results to add files"

            print(f"amber: saved run {recorded['id'][:12]} in {bundle}/ ({results})", file=sys.stderr)

            return 0

        # verify and rerun: the newest run by default, checked against the signer the verifier names.
        run_id = a.run_id or newest_run(a.bundle)

        if a.cmd == "describe":
            descriptor, text = describe(a.bundle, run_id, write=a.write, paper=a.paper, report=a.report)
            print(json.dumps(descriptor, indent=2) if a.json else text, end="" if not a.json else "\n")
            if a.write:
                where = os.path.relpath(a.bundle / "runs" / run_id)
                print(f"amber: wrote {where}/{PARAGRAPH_FILE} and {where}/{DESCRIPTOR_FILE}", file=sys.stderr)
            return 0

        signer = _expected_signer(a, run_id)

        if a.cmd == "verify":
            report = verify(a.bundle, run_id, **signer)
            print(json.dumps(report, indent=2))
            return 0 if report["verified"] else 2

        if a.cmd == "rerun":
            default_source = None
            if a.source is None and a.bundle.name == DEFAULT_BUNDLE:
                stmt = read_run(a.bundle, run_id)[0]
                if not (stmt["subject"][0].get("digest") or {}).get("sha256"):
                    default_source = str(a.bundle.resolve().parent)
            source = a.source or default_source
            result = rerun(
                a.bundle,
                run_id,
                _consent(a.yes),
                key=a.key,
                **signer,
                source=source,
                tsa=tsa,
                host_environment=a.host_environment,
                sign=a.sign,
            )
    except (RunError, OSError, KeyError, ValueError, TypeError, AttributeError, IndexError) as e:
        print(f"darnit-amber: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\namber: interrupted; nothing recorded", file=sys.stderr)
        return 130

    # Rerun: whether its results match the first run's, and where its state is kept.
    image, checkout = result.pop("image"), result.pop("checkout")
    diff = result["diff"] or {}
    differences = [
        f"{len(diff.get('versions', {}))} package version(s)" if diff.get("versions") else "",
        f"{len(diff.get('files', {}))} file(s)" if diff.get("files") else "",
    ]
    environment = {
        "same_environment": ", in the same environment",
        "different_environment": f", in an environment that differs by {' and '.join(filter(None, differences))}"
        " (see result.json)",
    }.get(result["grade"], "")
    if result["drift"]:
        outcome = "the following drifts were observed:\n\t" + "\n\t".join(result["drift"])
    else:
        outcome = "results identical to the first run" + environment
    signed = f"signed as run {result['id'][:12]}" if result["id"] else "not signed: --sign records it as a run"
    print(f"amber: {outcome}", file=sys.stderr)
    print(f"amber: rerun saved in {os.path.relpath(result['dir'])}/ ({signed})", file=sys.stderr)

    if not a.no_shell and sys.stdin.isatty():
        # A shell where the rerun ran, to look around or try things; its prompt says where you are.
        where = f"the rerun's container, in /{checkout.name}" if image else f"the rerun's checkout, {checkout}"
        print(f"\namber: opening a shell in {where}. Type `exit` to leave.\n", file=sys.stderr)
        prompt = f"[amber rerun {run_id[:12]}] \\w # "
        if image:
            flags = ("-t", "--hostname", f"amber-rerun-{run_id[:12]}", "-e", f"PS1={prompt}")
            # --norc: the image's .bashrc would set its own prompt.
            subprocess.run(
                program_argv(
                    docker_run(image, checkout, *flags)
                    + ["sh", "-c", "command -v bash >/dev/null && exec bash --norc || exec sh"],
                    checkout,
                )
            )
        else:
            try:
                subprocess.run(
                    program_argv([os.environ.get("SHELL") or "sh"], checkout),
                    cwd=checkout,
                    env={**os.environ, "PS1": prompt},
                )
            except ExecutableNotFoundError as exc:
                print(f"amber: cannot open a shell: {exc}", file=sys.stderr)

    return 2 if result["drift"] else 0


if __name__ == "__main__":
    sys.exit(main())
