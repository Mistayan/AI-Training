"""Distance helpers between named grid points (``City = (name, x, y)``).

- :func:`grid_distance_matrix`: shortest path lengths on a 4-connected grid with walls (what the arena uses).
- :func:`distances`: straight-line (Euclidean) distances, for when the map is unknown.
- :func:`get_city_pairs_distances`: Euclidean distances as a ``{(name_a, name_b): distance}`` dict.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Sequence

import numpy as np

from src.utils.algo.Dijkstra import NoPathError, PathFinder
from src.utils.algo.ISolver import City
from src.utils.metrics import measure_perf
from src.utils.my_maths import calculate_pair_distance

__all__ = [
    "UnreachableCheckpointError",
    "distances",
    "get_city_pairs_distances",
    "grid_distance_matrix",
]

_log = logging.getLogger(__name__)


class UnreachableCheckpointError(NoPathError, ValueError):
    """Two cities of a route are not connected on the grid (walls, or a city on a wall / off the grid)."""


def distances(cities: Sequence[City]) -> np.ndarray:
    """Symmetric ``n × n`` matrix of Euclidean distances between ``cities`` (zeros on the diagonal)."""
    coords = np.array([(x, y) for _, x, y in cities], dtype=float).reshape(-1, 2)
    diff = coords[:, None, :] - coords[None, :, :]
    return np.sqrt((diff**2).sum(axis=-1))


def grid_distance_matrix(grid: Sequence[Sequence[int | str]], cities: Sequence[City]) -> np.ndarray:
    """Shortest path length (number of moves) between every pair of ``cities`` on ``grid``.

    One breadth-first search per city (:meth:`PathFinder.distance_map`), so ``n`` BFS for ``n`` cities.

    :param grid: ``grid[y][x]``, ``0`` free, ``1`` wall (see docs/CONTRACTS.md).
    :param cities: ``(name, x, y)`` tuples.
    :returns: symmetric ``n × n`` float matrix, index order = ``cities`` order.
    :raises UnreachableCheckpointError: if a city is off the grid, or two cities are not connected.
    """
    finder = PathFinder(grid)
    n = len(cities)
    matrix = np.zeros((n, n), dtype=float)
    for name, x, y in cities:
        if not finder.in_bounds((x, y)):
            raise UnreachableCheckpointError(f"checkpoint {name!r} at ({x}, {y}) is outside the grid")
    for i, (name, x, y) in enumerate(cities):
        reachable = finder.distance_map((x, y))
        for j, (other, ox, oy) in enumerate(cities):
            if j == i:
                continue
            dist = reachable.get((ox, oy))
            if dist is None:
                raise UnreachableCheckpointError(
                    f"checkpoint {other!r} at ({ox}, {oy}) cannot be reached from {name!r} at ({x}, {y})"
                )
            matrix[i, j] = dist
    _log.debug("grid distance matrix for %d cities:\n%s", n, matrix)
    return matrix


@measure_perf
def get_city_pairs_distances(cities: Sequence[City]) -> dict[tuple[str, str], float]:
    """Euclidean distance of every unordered pair, as ``{(name_a, name_b): distance}`` (``a`` before ``b``)."""
    return dict(itertools.starmap(calculate_pair_distance, itertools.combinations(cities, 2)))
