"""MCP tools of the amber framework (`[mcp.tools]` in amber.toml, registered by `register_handlers()`)."""

from __future__ import annotations

import json
from pathlib import Path

from .rerun import failed, verify
from .utils import DEFAULT_BUNDLE, RunError, newest_run, read_run


def verify_amber_run(
    local_path: str = ".",
    run_id: str | None = None,
    bundle: str = DEFAULT_BUNDLE,
    pubkey: str | None = None,
    identity: str | None = None,
    issuer: str | None = None,
) -> str:
    """
    Verify a run recorded by `darnit-amber run`, as `darnit-amber verify` does. Read-only: it runs nothing.

    The signer is required, as the person gave it to you, never taken from the bundle: `pubkey` (a path to
    the researcher's public key) for a run signed with a key, or `identity` and `issuer` for a keyless one.
    A bundle names its own signer and carries its own key.pub, so checking a run against those shows only
    that it was not changed, not who made it.

    Args:
        local_path: the repository the bundle is in
        run_id: the run (default: the bundle's newest)
        bundle: the bundle, relative to local_path (default: .amber)
        pubkey: path to the researcher's public key (PEM), for a run signed with a key
        identity: for a keyless run, the signer's identity (an email address or a CI workflow URI)
        issuer: for a keyless run, the login's issuer, e.g. https://github.com/login/oauth

    Returns:
        JSON: every check and `verified`, or `error` when the run cannot be checked.
    """
    root = Path(local_path).resolve()
    where = root / bundle
    try:
        if not where.resolve().is_relative_to(root):
            raise RunError(f"{bundle} is not inside {local_path}")
        run_id = run_id or newest_run(where)
        if pubkey is not None and (identity is not None or issuer is not None):
            raise RunError("pass either pubkey or identity and issuer, not both")
        if pubkey is not None:
            report = verify(where, run_id, pubkey=Path(pubkey).expanduser())
        elif identity is not None or issuer is not None:
            if not identity or not issuer:
                raise RunError("pass both identity and issuer for keyless verification")
            report = verify(where, run_id, identity=identity, issuer=issuer)
        else:
            signing = read_run(where, run_id)[0]["predicate"]["signing"]
            if signing.get("method") == "sigstore":
                raise RunError(
                    "the run is signed keyless: pass identity and issuer for the signer the person expects"
                    " (do not copy them from the run)"
                )
            raise RunError(
                "the run is signed with a key: pass pubkey, the researcher's public key as the person gave"
                " it (not the bundle's key.pub)"
            )
    except (RunError, OSError, KeyError, ValueError, TypeError, AttributeError, IndexError) as e:
        return json.dumps({"verified": False, "error": str(e)}, indent=2)
    return json.dumps(report | {"failed": failed(report)}, indent=2)
