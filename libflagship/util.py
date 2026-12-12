import binascii
import struct


def enhex(s: bytes | bytearray) -> str:
    return binascii.b2a_hex(s).decode()


def unhex(s: str | bytes) -> bytes:
    return binascii.a2b_hex(s)


def b64e(s: bytes) -> str:
    return binascii.b2a_base64(s).decode().strip()


def b64d(s: str | bytes) -> bytes:
    return binascii.a2b_base64(s)


def ppcs_crc16(data: bytes) -> bytes:
    # CRC-16/XMODEM (poly 0x1021, init 0, unreflected, no final XOR), little-endian on the wire.
    return struct.pack("<H", binascii.crc_hqx(data, 0))
