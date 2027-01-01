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


_KEM_FUNCTIONS = ("keygen", "encapsulate", "decapsulate")
_SIGNATURE_FUNCTIONS = ("keygen", "sign", "verify")

# OIDs: NIST CSOR and RFC 8410. Security categories: NIST IR 8547, tables 3 and 5.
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
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    # EC key generation, where the call does not show ECDSA or ECDH.
    "EC": AlgorithmSpec(
        name="EC",
        primitive="unknown",
        oid="1.2.840.10045.2.1",
        crypto_functions=("keygen",),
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
    "EDDSA": AlgorithmSpec(
        name="EdDSA",
        primitive="signature",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "ED448": AlgorithmSpec(
        name="Ed448",
        primitive="signature",
        oid="1.3.101.113",
        curve="Ed448",
        crypto_functions=("keygen", "sign", "verify"),
        quantum_status="vulnerable",
        nist_quantum_security_level=0,
    ),
    "X448": AlgorithmSpec(
        name="X448",
        primitive="key-agree",
        oid="1.3.101.111",
        curve="X448",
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
        crypto_functions=("encrypt", "decrypt"),
        quantum_status="symmetric",
    ),
    "AES-GCM": AlgorithmSpec(
        name="AES-GCM",
        primitive="ae",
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
        crypto_functions=("digest",),
        quantum_status="symmetric",
    ),
    "HMAC": AlgorithmSpec(
        name="HMAC",
        primitive="mac",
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
        crypto_functions=("keyderive",),
        quantum_status="symmetric",
    ),
    # The OID and security category depend on the parameter set, so these have neither.
    "ML-KEM": AlgorithmSpec(
        name="ML-KEM",
        primitive="kem",
        crypto_functions=_KEM_FUNCTIONS,
        quantum_status="pqc_standardized",
    ),
    "ML-DSA": AlgorithmSpec(
        name="ML-DSA",
        primitive="signature",
        crypto_functions=_SIGNATURE_FUNCTIONS,
        quantum_status="pqc_standardized",
    ),
    "SLH-DSA": AlgorithmSpec(
        name="SLH-DSA",
        primitive="signature",
        crypto_functions=_SIGNATURE_FUNCTIONS,
        quantum_status="pqc_standardized",
    ),
    # Not interoperable with FIPS 203 and FIPS 204.
    "KYBER": AlgorithmSpec(
        name="Kyber",
        primitive="kem",
        crypto_functions=_KEM_FUNCTIONS,
        quantum_status="pqc_prestandard",
    ),
    "DILITHIUM": AlgorithmSpec(
        name="Dilithium",
        primitive="signature",
        crypto_functions=_SIGNATURE_FUNCTIONS,
        quantum_status="pqc_prestandard",
    ),
    **{
        f"ML-KEM-{size}": AlgorithmSpec(
            name=f"ML-KEM-{size}",
            primitive="kem",
            oid=f"2.16.840.1.101.3.4.4.{arc}",
            parameter_set=size,
            crypto_functions=_KEM_FUNCTIONS,
            quantum_status="pqc_standardized",
            nist_quantum_security_level=category,
        )
        for size, arc, category in (("512", 1, 1), ("768", 2, 3), ("1024", 3, 5))
    },
    **{
        f"ML-DSA-{size}": AlgorithmSpec(
            name=f"ML-DSA-{size}",
            primitive="signature",
            oid=f"2.16.840.1.101.3.4.3.{arc}",
            parameter_set=size,
            crypto_functions=_SIGNATURE_FUNCTIONS,
            quantum_status="pqc_standardized",
            nist_quantum_security_level=category,
        )
        for size, arc, category in (("44", 17, 2), ("65", 18, 3), ("87", 19, 5))
    },
    **{
        f"SLH-DSA-{params.upper()}": AlgorithmSpec(
            name=f"SLH-DSA-{params}",
            primitive="signature",
            oid=f"2.16.840.1.101.3.4.3.{arc}",
            parameter_set=params,
            crypto_functions=_SIGNATURE_FUNCTIONS,
            quantum_status="pqc_standardized",
            nist_quantum_security_level={"128": 1, "192": 3, "256": 5}[params[-4:-1]],
        )
        for arc, params in enumerate(
            (
                "SHA2-128s",
                "SHA2-128f",
                "SHA2-192s",
                "SHA2-192f",
                "SHA2-256s",
                "SHA2-256f",
                "SHAKE-128s",
                "SHAKE-128f",
                "SHAKE-192s",
                "SHAKE-192f",
                "SHAKE-256s",
                "SHAKE-256f",
            ),
            start=20,
        )
    },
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
    "CHACHA20POLY1305": "CHACHA20-POLY1305",
    "ECC": "EC",
    "RSASSA-PKCS1-V1_5": "RSA",
    "RSA-OAEP": "RSA",
    "RSA-PSS": "RSA",
    "RS256": "RSA",
    "PS256": "RSA",
    "ES256": "ECDSA",
    "MLKEM": "ML-KEM",
    "MLKEM512": "ML-KEM-512",
    "MLKEM768": "ML-KEM-768",
    "MLKEM1024": "ML-KEM-1024",
    "MLDSA": "ML-DSA",
    "MLDSA44": "ML-DSA-44",
    "MLDSA65": "ML-DSA-65",
    "MLDSA87": "ML-DSA-87",
    "SLHDSA": "SLH-DSA",
}

# AES-GCM has one OID per key size, so it is set only when the size is known.
_AES_GCM_OIDS: dict[str, str] = {
    "128": "2.16.840.1.101.3.4.1.6",
    "192": "2.16.840.1.101.3.4.1.26",
    "256": "2.16.840.1.101.3.4.1.46",
}
_AES_GCM_NAME_RE = re.compile(r"AES-?(128|192|256)-GCM")
_BY_OID: dict[str, str] = {spec.oid: key for key, spec in _CATALOG.items() if spec.oid}

_ASYMMETRIC_KEY_SIZE_RE = re.compile(
    r"(?:key_size\s*=\s*|modulusLength\s*:\s*|generate\w*\([^\)]*?)(\b(?:1024|2048|3072|4096|8192)\b)", re.I
)
_SYMMETRIC_KEY_SIZE_RE = re.compile(r"\b(?:aes[-_]?(128|192|256)|key_size\s*=\s*(128|192|256))\b", re.I)
_CURVE_RE = re.compile(r"\b(SECP256R1|SECP384R1|SECP521R1|P256|P-256|P384|P-384|P521|P-521|Ed25519|X25519)\b", re.I)


def lookup_algorithm(raw_name: str, snippet: str = "", metadata: dict[str, Any] | None = None) -> AlgorithmSpec:
    """Resolve a rule's algorithm name + matched snippet into canonical CycloneDX metadata."""
    meta = metadata or {}
    key = raw_name.strip().upper()
    param = None
    sized_gcm = _AES_GCM_NAME_RE.fullmatch(key)
    if sized_gcm:
        key, param = "AES-GCM", sized_gcm.group(1)
    base = _CATALOG.get(_ALIASES.get(key, key)) or _CATALOG.get(_BY_OID.get(str(meta.get("oid")), ""))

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

    param = param or base.parameter_set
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
        if curve is None and base.name in {"EC", "ECDSA", "ECDH"}:
            cm = _CURVE_RE.search(snippet)
            if cm:
                curve = cm.group(1)

    oid = meta.get("oid") or base.oid
    if base.name == "AES-GCM" and oid is None and param:
        oid = _AES_GCM_OIDS.get(param)

    return AlgorithmSpec(
        name=base.name,
        primitive=base.primitive,
        oid=oid,
        crypto_functions=base.crypto_functions,
        parameter_set=param,
        curve=curve,
        mode=base.mode,
        quantum_status=str(meta.get("quantum_status") or base.quantum_status),
        nist_quantum_security_level=base.nist_quantum_security_level,
    )
