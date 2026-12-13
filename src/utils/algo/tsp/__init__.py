"""TSP solvers. Use :func:`solve_tsp` unless you need a specific algorithm."""

from __future__ import annotations

from collections.abc import Collection, Sequence

import numpy as np

from src.utils.algo.ISolver import City, ISolver, TSPResult

#: Up to this many cities to visit (start excluded), the exact Held-Karp solver is fast enough (< 1 s).
EXACT_LIMIT = 12


def best_solver(n_cities: int) -> type[ISolver]:
    """Exact Held-Karp for small instances, nearest neighbour + 2-opt/Or-opt beyond."""
    from src.utils.algo.tsp.held_karp import HeldKarpSolver
    from src.utils.algo.tsp.tsp_hamilton import HamiltonianSolver

    return HeldKarpSolver if n_cities - 1 <= EXACT_LIMIT else HamiltonianSolver


def solve_tsp(
    cities: Sequence[City],
    start_index: int = 0,
    back_to_start: bool = False,
    visited: Collection[str] = (),
    matrix: np.ndarray | None = None,
) -> TSPResult:
    """Solve with the best solver for the instance size.

    :param matrix: optional distances replacing the Euclidean ones (see :class:`ISolver`).
    """
    remaining = len(cities) - len(set(visited))
    return best_solver(remaining)(cities, matrix=matrix).solve(start_index, back_to_start, visited)


__all__ = ["EXACT_LIMIT", "City", "ISolver", "TSPResult", "best_solver", "solve_tsp"]
