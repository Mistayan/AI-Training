"""Heuristic TSP solver: nearest neighbour, then 2-opt + Or-opt local search.

The local search is best-improvement: every iteration evaluates all 2-opt and Or-opt
moves at once (NumPy-vectorised delta evaluation, O(1) per candidate) and applies the
best one, until no move improves the tour by more than :data:`EPSILON`.

Open paths are handled by appending a *dummy* node at distance 0 from every city and
pinning it to the last position: the open path ``start → … → last`` is then the closed
tour ``start → … → last → dummy → start``, and the last real city is free to change.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np

from src.utils.algo.ISolver import City, ISolver

EPSILON = 1e-9
"""Minimum gain for a move to count as an improvement (guarantees termination)."""

_MAX_SEGMENT = 3
"""Longest segment moved by Or-opt."""

_Move = tuple[float, Callable[[], np.ndarray]]
"""A candidate move: its length delta and a function building the new tour."""


class HamiltonianSolver(ISolver):
    """Nearest neighbour construction improved by 2-opt and Or-opt until a local optimum."""

    exact = False

    def __init__(
        self, cities: Sequence[City], max_passes: int | None = None, matrix: np.ndarray | None = None
    ) -> None:
        """
        :param cities: the cities to visit.
        :param max_passes: maximum number of improving moves applied by the local search
            (``None``: until no improving move remains).
        :raises ValueError: if ``max_passes`` is negative.
        """
        super().__init__(cities, matrix)
        if max_passes is not None and max_passes < 0:
            raise ValueError(f"max_passes must be >= 0, got {max_passes}")
        self._max_passes = max_passes

    def _solve_indices(self, start: int, targets: list[int], back_to_start: bool) -> list[int]:
        nodes = [start, *targets]
        dist = self._matrix[np.ix_(nodes, nodes)]
        if not back_to_start:
            dist = np.pad(dist, ((0, 1), (0, 1)))  # dummy node, distance 0 to everything
        tour = _nearest_neighbour(dist, len(nodes))
        if not back_to_start:
            tour = np.append(tour, len(nodes))  # dummy pinned at the end
        tour = self._local_search(dist, tour, closed=back_to_start)
        if not back_to_start:
            tour = tour[:-1]
        return [nodes[k] for k in tour]

    def _local_search(self, dist: np.ndarray, tour: np.ndarray, closed: bool) -> np.ndarray:
        moves = 0
        while self._max_passes is None or moves < self._max_passes:
            two = _best_two_opt(dist, tour, closed)
            orm = _best_or_opt(dist, tour, closed)
            best = min((m for m in (two, orm) if m is not None), key=lambda m: m[0], default=None)
            if best is None or best[0] >= -EPSILON:
                break
            tour = best[1]()
            moves += 1
        self._log.debug("local search applied %d moves", moves)
        return tour


def _nearest_neighbour(dist: np.ndarray, n: int) -> np.ndarray:
    """Greedy path from local index 0 over local indices ``0..n-1``."""
    tour = [0]
    free = np.ones(n, dtype=bool)
    free[0] = False
    for _ in range(n - 1):
        row = np.where(free, dist[tour[-1], :n], np.inf)
        nxt = int(np.argmin(row))
        tour.append(nxt)
        free[nxt] = False
    return np.array(tour, dtype=np.intp)


def _best_two_opt(dist: np.ndarray, tour: np.ndarray, closed: bool) -> _Move | None:
    """Best 2-opt move: reverse ``tour[i+1 .. j]``. Returns ``(delta, apply)`` or None."""
    size = len(tour)
    j_max = size - 1 if closed else size - 2  # the dummy (open case) never moves
    if j_max < 2:
        return None
    nxt = np.roll(tour, -1)
    edge = dist[tour, nxt]
    delta = dist[np.ix_(tour, tour)] + dist[np.ix_(nxt, nxt)] - edge[:, None] - edge[None, :]
    idx = np.arange(size)
    valid = (idx[None, :] > idx[:, None] + 1) & (idx[None, :] <= j_max)
    delta = np.where(valid, delta, np.inf)
    flat = int(np.argmin(delta))
    i, j = divmod(flat, size)
    value = float(delta[i, j])
    if not np.isfinite(value):
        return None

    def apply() -> np.ndarray:
        new = tour.copy()
        new[i + 1 : j + 1] = tour[i + 1 : j + 1][::-1]
        return new

    return value, apply


def _best_or_opt(dist: np.ndarray, tour: np.ndarray, closed: bool) -> _Move | None:
    """Best Or-opt move: move ``tour[a .. a+s-1]`` (s = 1..3, either orientation) between
    ``tour[p]`` and ``tour[p+1]``. Returns ``(delta, apply)`` or None."""
    size = len(tour)
    last_movable = size - 1 if closed else size - 2
    nxt = np.roll(tour, -1)
    edge = dist[tour, nxt]
    p = np.arange(size)
    p_ok = p <= (size - 1 if closed else size - 2)  # open: never insert between dummy and start
    best: tuple[float, int, int, int, bool] | None = None
    for s in range(1, _MAX_SEGMENT + 1):
        a = np.arange(1, last_movable - s + 2)
        if a.size == 0 or size - s < 2:
            continue
        b = a + s - 1
        first, last = tour[a], tour[b]
        prev, after = tour[a - 1], tour[(b + 1) % size]
        removal = dist[prev, first] + dist[last, after] - dist[prev, after]
        fwd = dist[tour[None, :], first[:, None]] + dist[last[:, None], nxt[None, :]] - edge[None, :]
        rev = dist[tour[None, :], last[:, None]] + dist[first[:, None], nxt[None, :]] - edge[None, :]
        valid = p_ok[None, :] & ((p[None, :] < (a - 1)[:, None]) | (p[None, :] > b[:, None]))
        for reverse, insert in ((False, fwd), (True, rev)):
            if s == 1 and reverse:
                continue
            delta = np.where(valid, insert - removal[:, None], np.inf)
            flat = int(np.argmin(delta))
            k, pos = divmod(flat, size)
            value = float(delta[k, pos])
            if np.isfinite(value) and (best is None or value < best[0]):
                best = (value, int(a[k]), s, pos, reverse)
    if best is None:
        return None
    value, a0, s, pos, reverse = best

    def apply() -> np.ndarray:
        seg = tour[a0 : a0 + s]
        if reverse:
            seg = seg[::-1]
        rest = np.concatenate((tour[:a0], tour[a0 + s :]))
        at = pos + 1 if pos < a0 else pos + 1 - s
        return np.concatenate((rest[:at], seg, rest[at:]))

    return value, apply
