"""Canonical cryptographic algorithm metadata and normalization helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Strict CycloneDX 1.6 cryptoProperties.algorithmProperties.primitive enum values.
CYCLONEDX_PRIMITIVES: frozenset[str] = frozenset(
    {
        "drbg",
        "mac",
        "block-cipher",
        "stream-cipher",
        "signature",
        "hash",
        "pke",
        "xof",
        "kdf",
        "key-agree",
        "kem",
        "ae",
        "combiner",
        "other",
        "unknown",
    }
)


@dataclass(frozen=True)
class AlgorithmSpec:
    """Canonical cryptographic algorithm properties aligned with CycloneDX 1.6."""

    name: str
    primitive: str
    oid: str | None = None
    crypto_functions: tuple[str, ...] = ()
    parameter_set: str | None = None
    curve: str | None = None
    mode: str | None = None
    quantum_status: str = "unknown"
    nist_quantum_security_level: int | None = None


_CATALOG: dict[str, AlgorithmSpec] = {
    "RSA": AlgorithmSpec(
        name="RSA",
        primitive="pke",
        oid="1.2.840.113549.1.1.1",
        crypto_functions=("keygen", "encrypt", "decrypt", "sign", "verify"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "DSA": AlgorithmSpec(
        name="DSA",
        primitive="signature",
        oid="1.2.840.10040.4.1",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "ECDSA": AlgorithmSpec(
        name="ECDSA",
        primitive="signature",
        oid="1.2.840.10045.2.1",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "ECDH": AlgorithmSpec(
        name="ECDH",
        primitive="key-agree",
        oid="1.3.132.1.12",
        crypto_functions=("keygen", "keyderive"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "ED25519": AlgorithmSpec(
        name="Ed25519",
        primitive="signature",
        oid="1.3.101.112",
        curve="Ed25519",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "X25519": AlgorithmSpec(
        name="X25519",
        primitive="key-agree",
        oid="1.3.101.110",
        curve="X25519",
        crypto_functions=("keygen", "keyderive"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "DH": AlgorithmSpec(
        name="DH",
        primitive="key-agree",
        oid="1.2.840.113549.1.3.1",
        crypto_functions=("keygen", "keyderive"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "AES": AlgorithmSpec(
        name="AES",
        primitive="block-cipher",
        oid="2.16.840.1.101.3.4.1",
        crypto_functions=("encrypt", "decrypt"),
        quantum_status="symmetric",
    ),
    "AES-GCM": AlgorithmSpec(
        name="AES-GCM",
        primitive="ae",
        oid="2.16.840.1.101.3.4.1.46",
        mode="gcm",
        crypto_functions=("encrypt", "decrypt", "tag"),
        quantum_status="symmetric",
    ),
    "CHACHA20-POLY1305": AlgorithmSpec(
        name="ChaCha20-Poly1305",
        primitive="ae",
        oid="1.2.840.113549.1.9.16.3.18",
        crypto_functions=("encrypt", "decrypt", "tag"),
        quantum_status="symmetric",
    ),
    "SHA-256": AlgorithmSpec(
        name="SHA-256",
        primitive="hash",
        oid="2.16.840.1.101.3.4.2.1",
        parameter_set="256",
        crypto_functions=("digest",),
        quantum_status="symmetric",
    ),
    "SHA-384": AlgorithmSpec(
        name="SHA-384",
        primitive="hash",
        oid="2.16.840.1.101.3.4.2.2",
        parameter_set="384",
        crypto_functions=("digest",),
        quantum_status="symmetric",
    ),
    "SHA-512": AlgorithmSpec(
        name="SHA-512",
        primitive="hash",
        oid="2.16.840.1.101.3.4.2.3",
        parameter_set="512",
        crypto_functions=("digest",),
        quantum_status="symmetric",
    ),
    "SHA-1": AlgorithmSpec(
        name="SHA-1",
        primitive="hash",
        oid="1.3.14.3.2.26",
        parameter_set="160",
        crypto_functions=("digest",),
        quantum_status="weak",
        nist_quantum_security_level=0,
    ),
    "MD5": AlgorithmSpec(
        name="MD5",
        primitive="hash",
        oid="1.2.840.113549.2.5",
        parameter_set="128",
        crypto_functions=("digest",),
        quantum_status="weak",
        nist_quantum_security_level=0,
    ),
    "BLAKE2B": AlgorithmSpec(
        name="BLAKE2b",
        primitive="hash",
        oid="1.3.6.1.4.1.1722.12.2.1",
        crypto_functions=("digest",),
        quantum_status="symmetric",
    ),
    "HMAC": AlgorithmSpec(
        name="HMAC",
        primitive="mac",
        oid="1.2.840.113549.2.9",
        crypto_functions=("tag", "verify"),
        quantum_status="symmetric",
    ),
    "PBKDF2": AlgorithmSpec(
        name="PBKDF2",
        primitive="kdf",
        oid="1.2.840.113549.1.5.12",
        crypto_functions=("keyderive",),
        quantum_status="symmetric",
    ),
    "HKDF": AlgorithmSpec(
        name="HKDF",
        primitive="kdf",
        oid="1.2.840.113549.1.9.16.3.28",
        crypto_functions=("keyderive",),
        quantum_status="symmetric",
    ),
    "ML-KEM-768": AlgorithmSpec(
        name="ML-KEM-768",
        primitive="kem",
        oid="2.16.840.1.101.3.4.4.2",
        parameter_set="768",
        crypto_functions=("keygen", "encapsulate", "decapsulate"),
        quantum_status="pqc_standardized",
        nist_quantum_security_level=3,
    ),
    "ML-KEM-1024": AlgorithmSpec(
        name="ML-KEM-1024",
        primitive="kem",
        oid="2.16.840.1.101.3.4.4.3",
        parameter_set="1024",
        crypto_functions=("keygen", "encapsulate", "decapsulate"),
        quantum_status="pqc_standardized",
        nist_quantum_security_level=5,
    ),
    "ML-DSA": AlgorithmSpec(
        name="ML-DSA",
        primitive="signature",
        oid="2.16.840.1.101.3.4.3.18",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="pqc_standardized",
        nist_quantum_security_level=3,
    ),
    "ML-DSA-44": AlgorithmSpec(
        name="ML-DSA-44",
        primitive="signature",
        oid="2.16.840.1.101.3.4.3.17",
        parameter_set="44",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="pqc_standardized",
        nist_quantum_security_level=2,
    ),
    "ML-DSA-65": AlgorithmSpec(
        name="ML-DSA-65",
        primitive="signature",
        oid="2.16.840.1.101.3.4.3.18",
        parameter_set="65",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="pqc_standardized",
        nist_quantum_security_level=3,
    ),
    "ML-DSA-87": AlgorithmSpec(
        name="ML-DSA-87",
        primitive="signature",
        oid="2.16.840.1.101.3.4.3.19",
        parameter_set="87",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="pqc_standardized",
        nist_quantum_security_level=5,
    ),
    "TLS": AlgorithmSpec(
        name="TLS",
        primitive="other",
        crypto_functions=("other",),
        quantum_status="protocol",
    ),
}

_ALIASES: dict[str, str] = {
    "SHA256": "SHA-256",
    "SHA384": "SHA-384",
    "SHA512": "SHA-512",
    "SHA1": "SHA-1",
    "AESGCM": "AES-GCM",
    "AES-256-GCM": "AES-GCM",
    "AES-128-GCM": "AES-GCM",
    "CHACHA20POLY1305": "CHACHA20-POLY1305",
    "EDDSA": "ED25519",
    "EC": "ECDSA",
    "ECC": "ECDSA",
    "RSASSA-PKCS1-V1_5": "RSA",
    "RSA-OAEP": "RSA",
    "RSA-PSS": "RSA",
    "RS256": "RSA",
    "PS256": "RSA",
    "ES256": "ECDSA",
    "KYBER": "ML-KEM-768",
    "MLKEM768": "ML-KEM-768",
    "ML-KEM": "ML-KEM-768",
    "MLKEM1024": "ML-KEM-1024",
    "MLDSA": "ML-DSA",
    "MLDSA44": "ML-DSA-44",
    "MLDSA65": "ML-DSA-65",
    "MLDSA87": "ML-DSA-87",
    "DILITHIUM": "ML-DSA",
}

_ASYMMETRIC_KEY_SIZE_RE = re.compile(
    r"(?:key_size\s*=\s*|modulusLength\s*:\s*|generate\w*\([^\)]*?)(\b(?:1024|2048|3072|4096|8192)\b)"
)
_SYMMETRIC_KEY_SIZE_RE = re.compile(r"\b(?:aes[-_]?(128|192|256)|key_size\s*=\s*(128|192|256))\b", re.I)
_CURVE_RE = re.compile(r"\b(SECP256R1|SECP384R1|SECP521R1|P256|P-256|P384|P-384|P521|P-521|Ed25519|X25519)\b", re.I)


def lookup_algorithm(raw_name: str, snippet: str = "", metadata: dict[str, Any] | None = None) -> AlgorithmSpec:
    """Resolve a rule's algorithm name + matched snippet into canonical CycloneDX metadata."""
    meta = metadata or {}
    key = raw_name.strip().upper()
    canonical_key = _ALIASES.get(key, key)
    base = _CATALOG.get(canonical_key)

    if base is None:
        primitive = str(meta.get("primitive", "unknown"))
        if primitive not in CYCLONEDX_PRIMITIVES:
            primitive = "unknown"
        return AlgorithmSpec(
            name=raw_name.strip() or "unknown",
            primitive=primitive,
            oid=meta.get("oid"),
            crypto_functions=tuple(meta.get("crypto_functions", ()) or ()),
            quantum_status=str(meta.get("quantum_status", "unknown")),
        )

    param = base.parameter_set
    curve = base.curve
    if snippet:
        if param is None and base.name in {"RSA", "DSA", "DH"}:
            m = _ASYMMETRIC_KEY_SIZE_RE.search(snippet)
            if m:
                param = m.group(1)
        elif param is None and base.name in {"AES", "AES-GCM"}:
            sm = _SYMMETRIC_KEY_SIZE_RE.search(snippet)
            if sm:
                param = sm.group(1) or sm.group(2)
        if curve is None and base.name in {"ECDSA", "ECDH"}:
            cm = _CURVE_RE.search(snippet)
            if cm:
                curve = cm.group(1)

    return AlgorithmSpec(
        name=base.name,
        primitive=base.primitive,
        oid=meta.get("oid") or base.oid,
        crypto_functions=base.crypto_functions,
        parameter_set=param,
        curve=curve,
        mode=base.mode,
        quantum_status=str(meta.get("quantum_status") or base.quantum_status),
        nist_quantum_security_level=base.nist_quantum_security_level,
    )
