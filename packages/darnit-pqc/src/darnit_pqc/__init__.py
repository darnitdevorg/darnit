"""darnit-pqc: Post-Quantum Cryptography (PQC) readiness plugin for darnit."""

from pathlib import Path

from .implementation import PQCImplementation


def register() -> PQCImplementation:
    """Entry point called by darnit plugin discovery."""
    return PQCImplementation()


def get_framework_path() -> Path:
    """Return the path to the bundled ``pqc.toml`` framework definition."""
    return Path(__file__).parent / "pqc.toml"


__all__ = ["PQCImplementation", "get_framework_path", "register"]
