"""Common interface of every TSP solver.

A solver receives the cities once, computes the distance matrix once, and answers
``solve()`` calls. All solvers return the same :class:`TSPResult`, so the bots can
switch solver with a single argument.
"""

from __future__ import annotations

import itertools
import logging
from abc import ABC, abstractmethod
from collections.abc import Collection, Sequence
from typing import NamedTuple

import numpy as np

City = tuple[str, int, int]
"""A named point on the grid: ``(name, x, y)``."""


class TSPResult(NamedTuple):
    path: tuple[str, ...]
    """City names in visiting order. Starts with the start city; ends with it again when ``back_to_start``."""
    distance: float
    """Total Euclidean length of ``path``."""


def distance_matrix(cities: Sequence[City]) -> np.ndarray:
    """Symmetric ``n × n`` matrix of Euclidean distances, with zeros on the diagonal."""
    coords = np.array([(x, y) for _, x, y in cities], dtype=float).reshape(-1, 2)
    diff = coords[:, None, :] - coords[None, :, :]
    return np.sqrt((diff**2).sum(axis=-1))


def tour_length(matrix: np.ndarray, order: Sequence[int]) -> float:
    """Length of the open path visiting ``order`` (indices into ``matrix``)."""
    return float(sum(matrix[a, b] for a, b in itertools.pairwise(order)))


def _checked(matrix: np.ndarray, n: int) -> np.ndarray:
    m = np.array(matrix, dtype=float)
    if m.shape != (n, n):
        raise ValueError(f"matrix must be {n}x{n}, got {m.shape}")
    if not np.isfinite(m).all() or (m < 0).any():
        raise ValueError("matrix must be finite and non-negative (unreachable cities cannot be visited)")
    if not np.allclose(m, m.T) or not np.allclose(np.diag(m), 0):
        raise ValueError("matrix must be symmetric with a zero diagonal")
    return m


class ISolver(ABC):
    """Base class of the TSP solvers.

    Subclasses implement :meth:`_solve_indices` only; argument validation, ``visited``
    filtering and result formatting are done here, identically for every solver.
    """

    #: True when the solver always returns a shortest tour.
    exact: bool = False

    def __init__(self, cities: Sequence[City], matrix: np.ndarray | None = None) -> None:
        """
        :param cities: the cities to visit.
        :param matrix: optional ``n × n`` distances to use instead of Euclidean ones, e.g. shortest
            path lengths on a grid with walls. Must be symmetric, finite, non-negative, zero on the diagonal.
        :raises ValueError: on empty cities, duplicate names or an invalid matrix.
        """
        if not cities:
            raise ValueError("cities must not be empty")
        names = [c[0] for c in cities]
        if len(set(names)) != len(names):
            raise ValueError(f"city names must be unique: {names}")
        self._log = logging.getLogger(type(self).__name__)
        self._cities: tuple[City, ...] = tuple(cities)
        self._matrix: np.ndarray = distance_matrix(self._cities) if matrix is None else _checked(matrix, len(cities))

    @property
    def cities(self) -> tuple[City, ...]:
        return self._cities

    @property
    def distances(self) -> np.ndarray:
        """A copy of the distance matrix (index order = ``cities`` order)."""
        return self._matrix.copy()

    def solve(
        self,
        start_index: int = 0,
        back_to_start: bool = False,
        visited: Collection[str] = (),
    ) -> TSPResult:
        """Return the best tour found from ``cities[start_index]`` through every city not in ``visited``.

        :param start_index: index of the first city of the tour.
        :param back_to_start: if True, the tour returns to the start city (closed tour) and the
            start name is repeated at the end of ``path``.
        :param visited: names of cities to skip (the start city is never skipped).
        :raises IndexError: if ``start_index`` is out of range.
        :raises KeyError: if ``visited`` names a city that does not exist.
        """
        n = len(self._cities)
        if not 0 <= start_index < n:
            raise IndexError(f"start_index {start_index} out of range for {n} cities")
        names = [c[0] for c in self._cities]
        unknown = set(visited) - set(names)
        if unknown:
            raise KeyError(f"unknown visited cities: {sorted(unknown)}")
        targets = [i for i in range(n) if i != start_index and names[i] not in visited]

        order = self._solve_indices(start_index, targets, back_to_start) if targets else [start_index]
        if order[0] != start_index or sorted(order[1:]) != sorted(targets):
            raise AssertionError(f"{type(self).__name__} returned an invalid order: {order}")
        if back_to_start:
            order = [*order, start_index]
        self._log.debug("solved %d cities: %s", len(order), order)
        return TSPResult(tuple(names[i] for i in order), tour_length(self._matrix, order))

    @abstractmethod
    def _solve_indices(self, start: int, targets: list[int], back_to_start: bool) -> list[int]:
        """Return ``[start, *permutation_of_targets]`` minimising the path length.

        The length counts the edge back to ``start`` when ``back_to_start`` is True.
        Do not append ``start`` at the end: :meth:`solve` does it. ``targets`` is never empty.
        """

    def __str__(self) -> str:
        return type(self).__name__
