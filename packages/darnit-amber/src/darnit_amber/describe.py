"""
`darnit-amber describe`: the facts a paper needs about a recorded run, from the record alone (darnit #1522).

A run's signed statement (run.py) already holds what ran: the artifact and its digest, the command, the
container image, the environment lock, the result files and their digests, and who signed. `describe`
reads that statement and writes it in two forms, next to the attestations it came from:

  paper.json  the same facts as a fixed-shape descriptor (DESCRIPTOR_TYPE), for tools
  paper.md    a short, schematic "Artifact and reproduction" block a researcher can paste into a paper or
              an artifact appendix, with the run id and the command that repeats the run

Nothing here is inferred or looked up: every value is copied from the statement, and what the record does
not hold (hardware, for one) is said to be missing rather than guessed. No model is involved in this part.

With `--paper`, the descriptor also gets a `paper` section (paper.py): where the paper is, its digest, and,
once `darnit harness -f amber` has run control RE-02.04 and `--report` names its JSON report, the sentences
the model cited from the paper as stating the environment, the procedure and the results.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .paper import find_paper, statements_from_report, write_paper_text
from .utils import RunError, read_run, run_dir

DESCRIPTOR_TYPE = "https://darnit.dev/amber/paper-descriptor/v1"
DESCRIPTOR_FILE = "paper.json"
PARAGRAPH_FILE = "paper.md"

# What a run statement does not record today, named so the paragraph can say so (#1522).
NOT_RECORDED = ("hardware: cpu model, core count, memory, accelerators", "wall-clock duration")


def _container(runner: list[str]) -> dict[str, str] | None:
    """The image a run used, from its `runner` argv (environment.docker_run), or None for a host run."""
    if len(runner) < 3 or runner[1] != "run":
        return None
    image: dict[str, str] = {"runtime": runner[0], "image": runner[-1]}
    if "--platform" in runner[:-1]:
        image["platform"] = runner[runner.index("--platform") + 1]
    return image


def _environment(lock: dict[str, Any] | None) -> dict[str, Any]:
    """The lock (environment.build_lock) regrouped by what a reader asks: OS, runtimes, packages, variables."""
    if not lock:
        return {"recorded": False, "not_recorded": list(NOT_RECORDED) + ["operating system, runtimes, packages"]}

    release = lock.get("os_release") or {}
    runtimes: list[dict[str, Any]] = []
    packages: dict[str, list[dict[str, str | None]]] = {}
    for source in lock.get("sources") or []:
        resolver = source.get("resolver")
        if resolver == "python":
            runtimes.append(
                {
                    "name": "python",
                    "version": source.get("version"),
                    "venv": source.get("venv"),
                    "system": source.get("system"),
                }
            )
        elif resolver in ("pypi", "dpkg"):
            packages.setdefault(resolver, []).append({"name": source.get("name"), "version": source.get("version")})
    for found in packages.values():
        found.sort(key=lambda p: (p["name"] or "", p["version"] or ""))

    return {
        "recorded": True,
        "os": {
            "platform": (lock.get("platform") or {}).get("os"),
            "arch": (lock.get("platform") or {}).get("arch"),
            "distribution": release.get("id"),
            "version": release.get("version_id"),
        },
        "in_container": bool(lock.get("container")),
        "runtimes": runtimes,
        "packages": packages,
        "variables": dict(lock.get("env") or {}),
        "unresolved_files": len(lock.get("unresolved") or {}),
        "checkout_files_read": len(lock.get("checkout") or {}),
        "not_recorded": list(NOT_RECORDED),
    }


def describe_run(run_id: str, statement: dict[str, Any]) -> dict[str, Any]:
    """The descriptor of a run: its statement's facts in the shape of DESCRIPTOR_TYPE. Pure; copies, never infers."""
    predicate = statement["predicate"]
    subject = statement["subject"][0]
    signing = predicate.get("signing") or {}
    if signing.get("method") == "sigstore":
        signer: dict[str, Any] = {
            "method": "sigstore",
            "identity": signing.get("identity"),
            "issuer": signing.get("issuer"),
        }
    else:
        signer = {"method": "key", "key_fingerprint": signing.get("key_fingerprint")}

    return {
        "descriptor_type": DESCRIPTOR_TYPE,
        "run": {"id": run_id, "started_at": predicate.get("started_at"), "signer": signer},
        "artifact": {"name": subject.get("name"), "digest": subject.get("digest")},
        "procedure": {
            "command": predicate.get("command"),
            "container": _container(predicate.get("runner") or []),
            "exit_code": predicate.get("exit_code"),
            "rerun": f"darnit-amber rerun {run_id}",
        },
        "environment": _environment(predicate.get("environment")),
        "results": [
            {"path": path, "sha256": digest} for path, digest in sorted((predicate.get("outputs") or {}).items())
        ],
        "reruns": predicate.get("reruns"),
    }


def _digest_text(digest: dict[str, str] | None) -> str:
    if not digest:
        return "no digest recorded"
    return ", ".join(f"{kind} {value}" for kind, value in digest.items())


def render_markdown(descriptor: dict[str, Any]) -> str:
    """The paragraph: one heading, short labelled lines, nothing that is not in the descriptor."""
    run, artifact, procedure = descriptor["run"], descriptor["artifact"], descriptor["procedure"]
    environment, results = descriptor["environment"], descriptor["results"]
    lines = ["## Artifact and reproduction", ""]
    lines.append(f"- **Artifact:** `{artifact['name']}` ({_digest_text(artifact['digest'])}).")

    container = procedure["container"]
    where = (
        f"in the container image `{container['image']}`"
        + (f" ({container['platform']})" if container.get("platform") else "")
        if container
        else "on the host"
    )
    lines.append(f"- **Command:** `{procedure['command']}`, run {where}; exit code {procedure['exit_code']}.")

    if environment["recorded"]:
        os_info = environment["os"]
        distro = " ".join(filter(None, [os_info.get("distribution"), os_info.get("version")]))
        os_text = ", ".join(filter(None, [distro or os_info.get("platform"), os_info.get("arch")]))
        lines.append(
            f"- **Environment:** {os_text or 'not identified'}"
            + (" (in a container)." if environment["in_container"] else ".")
        )
        for runtime in environment["runtimes"]:
            place = f", venv `{runtime['venv']}`" if runtime.get("venv") else ""
            lines.append(
                f"- **Runtime:** {runtime['name']} {runtime.get('version') or '(version not recorded)'}{place}."
            )
        for resolver, label in (("pypi", "Python packages"), ("dpkg", "System packages")):
            found = environment["packages"].get(resolver) or []
            if found:
                shown = ", ".join(
                    f"{p['name']}=={p['version']}" if p["version"] else str(p["name"]) for p in found[:12]
                )
                more = f", and {len(found) - 12} more (see paper.json)" if len(found) > 12 else ""
                lines.append(f"- **{label}:** {shown}{more}.")
        if environment["variables"]:
            shown = ", ".join(f"`{k}={v}`" for k, v in sorted(environment["variables"].items()))
            lines.append(f"- **Variables:** {shown}.")
        if environment["unresolved_files"]:
            lines.append(
                f"- **Other files read:** {environment['unresolved_files']} outside the checkout not attributed to a package (digests in the run's lock)."
            )
    else:
        lines.append("- **Environment:** not recorded (the run was not traced).")

    if results:
        shown = "; ".join(
            f"`{r['path']}` sha256 `{r['sha256']}`" if r["sha256"] else f"`{r['path']}` (not produced)" for r in results
        )
        lines.append(f"- **Results:** {shown}.")
    else:
        lines.append("- **Results:** none named with `--results`.")

    signer = run["signer"]
    who = signer.get("identity") if signer["method"] == "sigstore" else f"key {signer.get('key_fingerprint')}"
    lines.append(
        f"- **Record:** run `{run['id']}` of {run['started_at']}, signed by {who}; copies of the results travel with it."
    )
    lines.append(f"- **To repeat:** `{procedure['rerun']}` (compare: `darnit-amber verify {run['id']}`).")
    lines.append(f"- **Not recorded:** {'; '.join(environment['not_recorded'])}.")

    paper = descriptor.get("paper")
    if paper:
        lines.append(
            f"- **Paper:** `{paper['source']}` (sha256 {paper['sha256']}), {paper['pages']} page(s); excerpt of {paper['excerpt_chars']} characters in `{paper['excerpt']}`."
        )
        statements = paper.get("statements")
        if statements is None:
            lines.append(
                "- **Paper states:** not read yet; run `darnit harness <checkout> -f amber --format json --output report.json` and `describe --paper ... --report report.json`."
            )
        elif statements["cited"]:
            lines.append(f"- **Paper states** (verbatim, as cited by {statements.get('model') or 'the model'}):")
            lines += [f"  - {quote}" for quote in statements["cited"]]
        else:
            lines.append(
                f"- **Paper states:** no accepted citation ({statements.get('status')}: {statements.get('reasoning')})."
            )
    return "\n".join(lines) + "\n"


def describe(
    bundle: Path,
    run_id: str,
    *,
    write: bool = False,
    paper: Path | None = None,
    report: Path | None = None,
) -> tuple[dict[str, Any], str]:
    """Describe a stored run; with `write`, store paper.json and paper.md in its directory.

    paper:  the paper to excerpt into `<bundle>/paper.txt` (paper.py); `Path()` means find it in the checkout.
    report: a `darnit harness --format json` report whose RE-02.04 result holds what the model cited.
    """
    statement = read_run(bundle, run_id)[0]
    descriptor = describe_run(run_id, statement)
    if paper is not None:
        if str(paper) in ("", "."):
            found = find_paper(bundle.resolve().parent)
            if found is None:
                raise RunError("no paper found next to the bundle; pass --paper <file>")
            paper = found
        descriptor["paper"] = write_paper_text(bundle, paper)
        if report is not None:
            descriptor["paper"]["statements"] = statements_from_report(report)
    elif report is not None:
        raise RunError("--report needs --paper")
    text = render_markdown(descriptor)
    if write:
        directory = run_dir(bundle, run_id)
        if not directory.is_dir():
            raise RunError(f"no run {run_id} in {bundle}")
        (directory / DESCRIPTOR_FILE).write_text(json.dumps(descriptor, indent=2) + "\n")
        (directory / PARAGRAPH_FILE).write_text(text)
    return descriptor, text
