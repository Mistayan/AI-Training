"""Cardinal directions, as numbered by the arena (``dir`` attribute of a player).

Grid convention (same as pytactx and the virtual arena): ``x`` grows to the east (right),
``y`` grows to the south (down), and the origin is the top-left corner.
"""

from __future__ import annotations

import enum
import math


class Orientation(enum.IntEnum):
    EAST = 0
    NORTH = 1
    WEST = 2
    SOUTH = 3

    @staticmethod
    def from_angle(angle: float) -> Orientation:
        """Map a compass angle in degrees (0 = north, clockwise) to the closest direction."""
        angle %= 360
        if angle >= 315 or angle < 45:
            return Orientation.NORTH
        if angle < 135:
            return Orientation.EAST
        if angle < 225:
            return Orientation.SOUTH
        return Orientation.WEST

    @staticmethod
    def from_delta(dx: float, dy: float) -> Orientation:
        """Direction of the vector ``(dx, dy)`` in grid coordinates (``y`` down)."""
        if dx == 0 and dy == 0:
            raise ValueError("a null vector has no direction")
        # atan2 with y down: east = 0°, south = 90°. Shift by 90° to get a compass angle (north = 0°).
        return Orientation.from_angle(math.degrees(math.atan2(dy, dx)) + 90)

    def get_coords_delta(self) -> tuple[int, int]:
        """``(dx, dy)`` of the tile in front of an agent facing this direction."""
        return _DELTAS[self]

    def opposite(self) -> Orientation:
        return Orientation((self + 2) % 4)


_DELTAS: dict[Orientation, tuple[int, int]] = {
    Orientation.EAST: (1, 0),
    Orientation.NORTH: (0, -1),
    Orientation.WEST: (-1, 0),
    Orientation.SOUTH: (0, 1),
}
