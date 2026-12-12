from datetime import datetime
from typing import Any, Self, TextIO

from .util import enhex


class PacketWriter:
    def __init__(self, fd: TextIO) -> None:
        self.fd = fd

    @staticmethod
    def timestamp() -> str:
        return datetime.now().isoformat()

    @classmethod
    def open(cls, filename: str, append: bool = True) -> Self:
        fd = open(filename, "a" if append else "w")  # noqa: SIM115 -- owned by the returned PktDump, closed by close()
        fd.write(f"# ========== {cls.timestamp()} Logging starts ==========\n")
        return cls(fd)

    def close(self) -> None:
        if not self.fd.closed:
            self.fd.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def write(self, data: bytes, addr: tuple[Any, ...], type: str = "-") -> None:
        self.fd.write(f"{self.timestamp()} {type} {addr[0]}:{addr[1]} {enhex(data)}\n")

    def rx(self, data: bytes, addr: tuple[Any, ...]) -> None:
        self.write(data, addr, type="RX")

    def tx(self, data: bytes, addr: tuple[Any, ...]) -> None:
        self.write(data, addr, type="TX")
