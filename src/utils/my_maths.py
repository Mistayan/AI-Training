"""Small geometry helpers."""

from __future__ import annotations

import math


def euclidean_distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Euclidean distance between the points ``a = (x1, y1)`` and ``b = (x2, y2)``."""
    return math.dist(a, b)


def calculate_pair_distance(
    city1: tuple[str, int, int], city2: tuple[str, int, int], distance_type: type = float
) -> tuple[tuple[str, str], float]:
    """Return ``((name1, name2), distance)`` for two cities ``(name, x, y)``.

    :param distance_type: numeric type of the distance (``float`` by default, ``int`` truncates).
    """
    return (city1[0], city2[0]), distance_type(math.dist(city1[1:], city2[1:]))
