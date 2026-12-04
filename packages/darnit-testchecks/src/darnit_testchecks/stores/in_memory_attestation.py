"""In-memory AttestationStore reference backend (feature 033 T020)."""

from __future__ import annotations


class InMemoryAttestationStore:
    """Dict-backed AttestationStore for tests.

    Records every write as (bundle_id, bundle_bytes, content_type) in
    ``self._state`` (a list). Tests assert on it directly.

    Also implements the additive protocol extension (feature 033 T015):
    ``list_bundles()`` and ``read_bundle()``.
    """

    def __init__(self, **kwargs) -> None:
        self._state: list[tuple[str, bytes, str]] = []

    def write(self, bundle_id: str, bundle_bytes: bytes, content_type: str) -> None:
        self._state.append((bundle_id, bundle_bytes, content_type))

    def close(self) -> None:
        return None

    def list_bundles(self) -> list[str]:
        """List stored bundle ids.

        Returns:
            A list of bundle id strings. May be empty if no bundles
            have been stored.
        """
        return [bundle_id for bundle_id, _, _ in self._state]

    def read_bundle(self, bundle_id: str) -> bytes | None:
        """Read a stored attestation bundle by id.

        Args:
            bundle_id: The stable identifier of the bundle to read.

        Returns:
            The bundle bytes, or None if the bundle is not found.
        """
        for bid, data, _ in self._state:
            if bid == bundle_id:
                return data
        return None


__all__ = ["InMemoryAttestationStore"]
