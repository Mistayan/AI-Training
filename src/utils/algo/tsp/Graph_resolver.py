"""Christofides approximation (networkx): a tour at most 1.5× the optimum, in O(n³)."""

from __future__ import annotations

import itertools

import networkx as nx

from src.utils.algo.ISolver import ISolver


class ChristofidesSolver(ISolver):
    """Guaranteed ≤ 1.5 × optimal on metric instances (Euclidean distances are metric).

    Used as a reference to check the heuristics; :class:`HamiltonianSolver` is usually better in practice.
    """

    exact = False

    def _solve_indices(self, start: int, targets: list[int], back_to_start: bool) -> list[int]:
        nodes = [start, *targets]
        if len(nodes) <= 3:
            # Every order of up to two targets is optimal up to direction: pick the shorter one.
            orders = [nodes, [start, *reversed(targets)]]
            return min(orders, key=lambda o: self._length(o, back_to_start))
        graph = nx.Graph()
        for i, a in enumerate(nodes):
            for b in nodes[i + 1:]:
                graph.add_edge(a, b, weight=float(self._matrix[a, b]))
        cycle = nx.approximation.christofides(graph, weight="weight")[:-1]  # closed tour, drop the repeat
        # Rotate the cycle so that it starts at `start`, then pick the better direction.
        k = cycle.index(start)
        cycle = cycle[k:] + cycle[:k]
        candidates = [cycle, [start, *reversed(cycle[1:])]]
        if not back_to_start:
            # Open path: also try splitting the cycle elsewhere (every candidate is a valid order).
            candidates += [[start, *cycle[k2:], *cycle[1:k2]] for k2 in range(1, len(cycle))]
        return min(candidates, key=lambda o: self._length(o, back_to_start))

    def _length(self, order: list[int], back_to_start: bool) -> float:
        total = sum(self._matrix[a, b] for a, b in itertools.pairwise(order))
        return float(total + (self._matrix[order[-1], order[0]] if back_to_start else 0.0))
