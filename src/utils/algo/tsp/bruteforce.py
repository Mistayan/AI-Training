"""Exhaustive TSP solver: the reference implementation the other solvers are tested against."""

from __future__ import annotations

import itertools
import logging

from src.utils.algo.ISolver import ISolver

logger = logging.getLogger(__name__)

MAX_TARGETS = 10
"""Largest number of targets accepted (10! = 3 628 800 orders)."""


class BruteForceSolver(ISolver):
    """Try every order of the targets and keep the shortest.

    Only the ``(n - 1)!`` orders of the cities other than the start are enumerated. For a
    closed tour, a tour and its reverse have the same length, so only orders with
    ``perm[0] <= perm[-1]`` are measured.

    >>> BruteForceSolver([("A", 0, 0), ("B", 3, 0), ("C", 3, 4)]).solve().path
    ('A', 'B', 'C')
    """

    exact = True

    def _solve_indices(self, start: int, targets: list[int], back_to_start: bool) -> list[int]:
        """Return ``[start, *best_order]`` by exhaustive search.

        :raises ValueError: if there are more than :data:`MAX_TARGETS` targets.
        """
        if len(targets) > MAX_TARGETS:
            raise ValueError(
                f"BruteForceSolver accepts at most {MAX_TARGETS} targets, got {len(targets)}; "
                "use HeldKarpSolver or solve_tsp() for larger instances"
            )
        dist: list[list[float]] = self._matrix.tolist()
        best_order: tuple[int, ...] = tuple(targets)
        best_length = float("inf")
        for perm in itertools.permutations(targets):
            if back_to_start and perm[0] > perm[-1]:
                continue  # its reverse is measured instead
            length = dist[start][perm[0]]
            for a, b in itertools.pairwise(perm):
                length += dist[a][b]
            if back_to_start:
                length += dist[perm[-1]][start]
            if length < best_length:
                best_length = length
                best_order = perm
        logger.debug("best length %s for %d targets", best_length, len(targets))
        return [start, *best_order]


TSP = BruteForceSolver
"""Backward-compatible alias."""
