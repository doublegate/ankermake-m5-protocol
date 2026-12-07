"""Golden vectors for the login ECDH and the PPPP CRC-16 (T-04.1-04).

tinyec and crcmod were replaced by pycryptodomex and the standard library. These vectors were
recorded from the old implementations (tinyec 0.4.0, crcmod 1.7) and must stay byte-identical:
the Anker login API and the printer's PPPP stack depend on them. Two independent checks anchor
them as well: private scalar 1 yields the P-256 generator point, and CRC-16/XMODEM of
"123456789" is the published check value 0x31C3.
"""

import pytest

from libflagship import megajank
from libflagship.util import ppcs_crc16

PASSWORD = b"correct horse battery staple"
P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551

ECDH_VECTORS = [
    (
        1,
        "046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c2964fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5",
        "KKK09QRmyTbHjfdXwUZi6lVoNRmN5oy6lwV9aCMqmJE=",
    ),
    (
        2,
        "047cf27b188d034f7e8a52380304b51ac3c08969e277f21b35a60b48fc4766997807775510db8ed040293d9ac69f7430dbba7dade63ce982299e04b79d227873d1",
        "3Gxi+uoGqG7Z4PqHXZTOM9qB61r4D+VhIHtvafhkmQ0=",
    ),
    (
        0x1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF,
        "04471c3e758c4904285bba7e53118ed0f524adeb0757d25bd2f8e7b0d76dfa714cdd520f7aca8a8b917acc37f51de8f0c9bbe3ad858382e702dc25a12d09f7a858",
        "Y21hymwmPQEjUopKWmrl/deQI0EKOn+xVZb24vrPgWs=",
    ),
    (
        P256_N - 1,
        "046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296b01cbd1c01e58065711814b583f061e9d431cca994cea1313449bf97c840ae0a",
        "KKK09QRmyTbHjfdXwUZi6lVoNRmN5oy6lwV9aCMqmJE=",
    ),
]


@pytest.mark.parametrize("private, public_hex, ciphertext", ECDH_VECTORS)
def test_login_ecdh_matches_the_recorded_vectors(private, public_hex, ciphertext):
    public, encrypted = megajank.ecdh_encrypt_login_password(PASSWORD, private_key=private)
    assert public == public_hex
    assert encrypted == ciphertext


def test_login_ecdh_uses_a_fresh_key_each_time():
    first = megajank.ecdh_encrypt_login_password(PASSWORD)
    second = megajank.ecdh_encrypt_login_password(PASSWORD)
    assert first[0] != second[0] and first[1] != second[1]
    assert first[0].startswith("04") and len(first[0]) == 130


def test_ecdh_is_symmetric_with_an_independent_key_pair():
    from Cryptodome.Protocol.DH import key_agreement
    from Cryptodome.PublicKey import ECC

    a, b = ECC.generate(curve="P-256"), ECC.generate(curve="P-256")
    raw = lambda z: z  # noqa: E731 - the shared X coordinate, as the login protocol uses it
    assert key_agreement(static_priv=a, static_pub=b.public_key(), kdf=raw) == key_agreement(
        static_priv=b, static_pub=a.public_key(), kdf=raw
    )


@pytest.mark.parametrize(
    "data, crc_hex",
    [
        (b"", "0000"),
        (b"\x00", "0000"),
        (b"123456789", "c331"),  # CRC-16/XMODEM check value 0x31C3, little-endian on the wire
        (bytes(range(256)), "557e"),
        (b"\xf1\xd1\x00\x10" * 5, "625d"),
    ],
)
def test_pppp_crc16_matches_the_recorded_vectors(data, crc_hex):
    assert ppcs_crc16(data).hex() == crc_hex
