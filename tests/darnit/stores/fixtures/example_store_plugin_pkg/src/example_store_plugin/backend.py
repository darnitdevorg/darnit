"""Minimal no-op AttestationStore for entry-point discovery tests."""

from __future__ import annotations


class ExampleAttestationStore:
    """Records writes to a class-level list. Testing-only.

    Also implements the additive protocol extension (feature 033 T015):
    ``list_bundles()`` and ``read_bundle()``.
    """

    _writes: list[tuple[str, bytes, str]] = []

    def __init__(self, **kwargs) -> None:
        pass

    def write(self, bundle_id: str, bundle_bytes: bytes, content_type: str) -> None:
        type(self)._writes.append((bundle_id, bundle_bytes, content_type))

    def list_bundles(self) -> list[str]:
        """List stored bundle ids.

        Returns:
            A list of bundle id strings. May be empty if no bundles
            have been stored.
        """
        return [bundle_id for bundle_id, _, _ in type(self)._writes]

    def read_bundle(self, bundle_id: str) -> bytes | None:
        """Read a stored attestation bundle by id.

        Args:
            bundle_id: The stable identifier of the bundle to read.

        Returns:
            The bundle bytes, or None if the bundle is not found.
        """
        for bid, data, _ in type(self)._writes:
            if bid == bundle_id:
                return data
        return None

    def close(self) -> None:
        return None
