"""PQCImplementation: Post-Quantum Cryptography readiness framework plugin."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path


class PQCImplementation:
    """Compliance implementation for ``darnit-pqc`` (#840)."""

    @property
    def name(self) -> str:
        return "pqc"

    @property
    def display_name(self) -> str:
        return "Post-Quantum Cryptography Readiness"

    @property
    def version(self) -> str:
        try:
            return importlib.metadata.version("darnit-pqc")
        except importlib.metadata.PackageNotFoundError:
            return "dev"

    @property
    def spec_version(self) -> str:
        return "NIST IR 8547 (October 2026)"

    def get_framework_config_path(self) -> Path | None:
        from importlib.resources import files

        resource = files(__package__) / "pqc.toml"
        path = Path(str(resource))
        if not path.is_file():
            raise FileNotFoundError(f"pqc.toml not found in installed darnit_pqc package at {path}.")
        return path

    def register_handlers(self) -> None:
        """Register ``pqc_inventory`` under the ``pqc`` plugin context."""
        from .handlers import register_handlers

        register_handlers()
