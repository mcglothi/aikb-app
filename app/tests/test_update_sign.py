"""RFC 8032 section 7.1 test vectors and strict decoding checks."""
import base64
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app import update_sign
from aikb_app.update_sign import verify

VECTORS = [
    (
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
        "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]
KEY, _, SIGNATURE = map(bytes.fromhex, VECTORS[0])


def flip(data, index):
    return data[:index] + bytes([data[index] ^ 1]) + data[index + 1:]


@pytest.mark.parametrize("key,message,signature", [tuple(map(bytes.fromhex, v)) for v in VECTORS])
def test_rfc8032(key, message, signature):
    assert verify(key, message, signature)
    assert not verify(flip(key, 0), message, signature)
    assert not verify(key, flip(message, 0) if message else b"\x01", signature)
    assert not verify(key, message, flip(signature, 0))
    assert not verify(key, message, flip(signature, 32))


def test_noncanonical_scalar():
    order = 2**252 + 27742317777372353535851937790883648493
    s = int.from_bytes(SIGNATURE[32:], "little")
    assert not verify(KEY, b"", SIGNATURE[:32] + (s + order).to_bytes(32, "little"))


@pytest.mark.parametrize("point", [
    bytes(32),                     # order four
    b"\x01" + bytes(31),           # identity
    b"\x01" + bytes(30) + b"\x80", # negative zero
    (2**255 - 19).to_bytes(32, "little"),  # y out of range
    (2).to_bytes(32, "little"),           # no square root
])
def test_reject_points(point):
    assert not verify(point, b"", SIGNATURE)
    assert not verify(KEY, b"", point + SIGNATURE[32:])


@pytest.mark.parametrize("signature", [b"", SIGNATURE[:-1], SIGNATURE + b"\0"])
def test_bad_signature_length(signature):
    assert not verify(KEY, b"", signature)
    assert not verify(b"", b"", SIGNATURE)


def test_the_release_key_matches_the_key_in_the_app():
    # A harmless text, signed once with the key that signs AIKB releases.
    signature = base64.b64decode("Fm4T238a1Ve6sr/CdvWHO5X9ZLYDrrJ6kLs4szj+2flG4Hsc7EKaVLAWKIwWx68wR+wn7UmPVe/obPpE74slAA==")
    assert verify(update_sign.PUBLIC_KEY, b"AIKB update key check\n", signature)
    assert not verify(update_sign.PUBLIC_KEY, b"AIKB update key check", signature)
