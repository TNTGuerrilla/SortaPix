"""Whether an update comes from the maker of SortaPix.

Checksums come from the same place as the updates, so whoever could publish
there could also publish a checksum. The key for signing is not there.
"""
import base64
import binascii
from pathlib import Path

KEYS = Path(__file__).with_name("update_keys.txt")


def public_keys():
    lines = (line.strip() for line in KEYS.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def written(public_key):
    return base64.b64encode(public_key.public_bytes_raw()).decode("ascii")


def _signed(version, sha256):
    # With the version, so that an old release cannot be offered as a new one.
    return f"SortaPix update\n{version}\n{sha256}\n".encode("ascii")


def sign(private_key, version, sha256):
    return base64.b64encode(private_key.sign(_signed(version, sha256))).decode("ascii")


def is_valid(version, sha256, signature, keys=None):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        signature = base64.b64decode(signature.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    for key in public_keys() if keys is None else keys:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(signature, _signed(version, sha256))
            return True
        except (InvalidSignature, ValueError):
            pass
    return False
