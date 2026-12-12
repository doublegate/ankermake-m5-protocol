from typing import Self, SupportsInt


class CyclicU16(int):
    """Cyclic 16-bit unsigned numbers, with special handling of wraparound

    When dealing with 16-bit counters, special care must be taken when
    overflowinging the number. For example, consider two increasing counter
    variables, x and y. At a point in time, we have:

        x == 0xFFF2
        y == 0xFFF5

    At this time `x < y` works, as expected. However, 12 steps later, we have:

        x == 0xFFFE
        y == 0x0001

    which will invert the result of `x < y`, even though the counters have
    increased at the same rate.

    Comparison therefore uses serial-number arithmetic (RFC 1982): `x < y`
    when y is ahead of x by less than half the number space (0x8000), so

       x, y = 0xFFFE, 0x0001

       (x < y) == False

    but:

       x, y = CyclicU16(0xFFFE), CyclicU16(0x0001)

       (x < y) == True

    The ordering is relative, so it holds wherever the wrap happens and for
    any distance below 0x8000 (an earlier fixed 0x100 window misordered
    counters more than 256 apart across the wrap). Counters compared here
    are never that far apart: the PPPP channels keep at most a few dozen
    packets in flight.
    """

    _HALF = 0x8000

    def __new__(cls, k: SupportsInt) -> Self:
        return int.__new__(cls, cls.trunc(k))

    @staticmethod
    def trunc(n: SupportsInt) -> int:
        return int(n) & 0xFFFF

    def __hash__(self) -> int:
        return int(self)

    def __add__(self, k: SupportsInt) -> Self:
        return type(self)(int(self) + int(k))

    def __sub__(self, k: SupportsInt) -> Self:
        return type(self)(int(self) - int(k))

    def __eq__(self, k: object) -> bool:
        return int(self) == self.trunc(k)  # type: ignore[arg-type]  # compares with anything int() accepts

    def __ne__(self, k: object) -> bool:
        return not self.__eq__(k)

    def __lt__(self, other: SupportsInt) -> bool:
        # other is ahead of self by less than half the space
        diff = self.trunc(int(other) - int(self))
        return 0 < diff < self._HALF

    def __gt__(self, other: SupportsInt) -> bool:
        # self is ahead of other by less than half the space
        diff = self.trunc(int(self) - int(other))
        return 0 < diff < self._HALF

    def __le__(self, other: SupportsInt) -> bool:
        return not self.__gt__(other)

    def __ge__(self, other: SupportsInt) -> bool:
        return not self.__lt__(other)
