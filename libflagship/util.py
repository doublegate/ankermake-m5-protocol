import binascii
import struct


def enhex(s):
    return binascii.b2a_hex(s).decode()


def unhex(s):
    return binascii.a2b_hex(s)


def b64e(s):
    return binascii.b2a_base64(s).decode().strip()


def b64d(s):
    return binascii.a2b_base64(s)


def ppcs_crc16(data):
    # CRC-16/XMODEM (poly 0x1021, init 0, unreflected, no final XOR), little-endian on the wire.
    return struct.pack("<H", binascii.crc_hqx(data, 0))
