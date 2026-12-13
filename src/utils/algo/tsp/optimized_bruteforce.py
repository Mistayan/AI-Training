"""Exact TSP solver: depth-first branch and bound.

The search extends a partial path one city at a time, nearest city first, and abandons
a branch as soon as a lower bound on any completion is not better than the best tour
found so far. The first upper bound comes from a nearest-neighbour tour improved by 2-opt.

Lower bound (minimum spanning tree bound)
-----------------------------------------
Let the partial path end at ``cur`` with length ``L`` and let ``U`` be the unvisited cities.

* Open path: the rest of the path is ``cur -> u1 -> ... -> uk``, a Hamiltonian path over
  ``{cur} ∪ U``. A Hamiltonian path is a spanning tree of those cities, so its length is at
  least ``MST({cur} ∪ U)``.
* Closed tour: the rest is ``cur -> u1 -> ... -> uk -> start``, a Hamiltonian path over
  ``{cur} ∪ U ∪ {start}``, hence at least ``MST({cur} ∪ U ∪ {start})``.

So ``L + MST(...)`` never exceeds the length of any completion: the bound is admissible and
the search stays exact. MST lengths depend only on the set of cities, so they are cached by
bitmask.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Sequence

from src.utils.algo.ISolver import ISolver

__all__ = ["BranchAndBoundSolver"]

_log = logging.getLogger(__name__)

_EPS = 1e-9


def _nearest_neighbour_two_opt(
    dist: Sequence[Sequence[float]], start: int, targets: Sequence[int], back_to_start: bool
) -> list[int]:
    """Quick heuristic tour ``[start, *targets permuted]``: nearest neighbour, then 2-opt until no gain."""
    order = [start]
    remaining = set(targets)
    while remaining:
        last = order[-1]
        nxt = min(remaining, key=lambda c: (dist[last][c], c))
        order.append(nxt)
        remaining.remove(nxt)

    n = len(order)
    improved = True
    while improved:
        improved = False
        for i in range(1, n - 1):
            a, b = order[i - 1], order[i]
            for j in range(i + 1, n):
                c = order[j]
                if j + 1 < n:
                    e: int | None = order[j + 1]
                else:
                    e = start if back_to_start else None
                old = dist[a][b] + (dist[c][e] if e is not None else 0.0)
                new = dist[a][c] + (dist[b][e] if e is not None else 0.0)
                if new < old - _EPS:
                    order[i : j + 1] = reversed(order[i : j + 1])
                    a, b = order[i - 1], order[i]
                    improved = True
    return order


def _path_length(dist: Sequence[Sequence[float]], order: Sequence[int], back_to_start: bool) -> float:
    total = sum(dist[a][b] for a, b in itertools.pairwise(order))
    if back_to_start and len(order) > 1:
        total += dist[order[-1]][order[0]]
    return total


class BranchAndBoundSolver(ISolver):
    """Exact solver: depth-first branch and bound with a minimum-spanning-tree lower bound.

    Practical up to roughly 15-20 targets on spread-out instances; refuses more than
    :attr:`MAX_TARGETS` targets.
    """

    exact = True
    MAX_TARGETS = 25

    def _solve_indices(self, start: int, targets: list[int], back_to_start: bool) -> list[int]:
        if len(targets) > self.MAX_TARGETS:
            raise ValueError(
                f"BranchAndBoundSolver handles at most {self.MAX_TARGETS} targets, got {len(targets)}"
            )
        dist: list[list[float]] = self._matrix.tolist()

        best_order = _nearest_neighbour_two_opt(dist, start, targets, back_to_start)
        best_len = _path_length(dist, best_order, back_to_start)

        # Local indices: 0..m-1 for targets; bitmask sets over locals; ``start`` handled apart.
        m = len(targets)
        full = (1 << m) - 1
        d_start = [dist[start][t] for t in targets]
        d_loc = [[dist[a][b] for b in targets] for a in targets]
        mst_cache: dict[tuple[int, bool], float] = {}

        def mst(mask: int, with_start: bool) -> float:
            """Prim's MST length over the targets in ``mask`` (plus ``start`` if ``with_start``)."""
            key = (mask, with_start)
            cached = mst_cache.get(key)
            if cached is not None:
                return cached
            nodes = [i for i in range(m) if mask >> i & 1]
            total = 0.0
            if with_start:
                key_dist = [d_start[i] for i in nodes]
            elif nodes:
                first = nodes.pop()
                key_dist = [d_loc[first][i] for i in nodes]
            else:
                key_dist = []
            while nodes:
                k = min(range(len(nodes)), key=key_dist.__getitem__)
                total += key_dist[k]
                u = nodes[k]
                nodes[k] = nodes[-1]
                key_dist[k] = key_dist[-1]
                nodes.pop()
                key_dist.pop()
                row = d_loc[u]
                for idx, v in enumerate(nodes):
                    if row[v] < key_dist[idx]:
                        key_dist[idx] = row[v]
            mst_cache[key] = total
            return total

        path: list[int] = []  # local indices
        best_local: list[int] | None = None
        nodes_explored = 0

        def search(cur: int, visited: int, length: float) -> None:
            # ``cur`` is a local index, or -1 for the start city.
            nonlocal best_len, best_local, nodes_explored
            nodes_explored += 1
            if visited == full:
                total = length + (d_start[cur] if back_to_start else 0.0)
                if total < best_len - _EPS:
                    best_len = total
                    best_local = path.copy()
                return
            unvisited = full & ~visited
            row = d_start if cur < 0 else d_loc[cur]
            children = sorted((i for i in range(m) if unvisited >> i & 1), key=row.__getitem__)
            for nxt in children:
                new_len = length + row[nxt]
                if new_len >= best_len - _EPS:
                    continue
                rest = unvisited & ~(1 << nxt)
                # Remaining route covers {nxt} ∪ rest (∪ {start} when closing).
                bound = new_len + mst(rest | (1 << nxt), back_to_start)
                if bound >= best_len - _EPS:
                    continue
                path.append(nxt)
                search(nxt, visited | (1 << nxt), new_len)
                path.pop()

        search(-1, 0, 0.0)
        _log.debug("branch and bound: %d nodes, %d cached MSTs", nodes_explored, len(mst_cache))
        if best_local is None:
            return best_order
        return [start, *(targets[i] for i in best_local)]
