"""Exact TSP solver: Held–Karp dynamic programming over bitmasks, vectorised with NumPy."""

from __future__ import annotations

import numpy as np

from src.utils.algo.ISolver import ISolver

#: Above this many targets the DP table (``2**m × m`` float64) no longer fits comfortably in memory.
MAX_TARGETS = 20


class HeldKarpSolver(ISolver):
    """Held–Karp DP, O(m²·2ᵐ) time and O(m·2ᵐ) memory, with ``m = len(targets)``.

    ``dp[mask, j]`` is the length of the shortest path leaving ``start``, visiting exactly the
    targets in ``mask`` and ending at target ``j``. Masks are processed layer by layer (by number of
    set bits), so each layer is a handful of vectorised NumPy operations.
    """

    exact = True

    def _solve_indices(self, start: int, targets: list[int], back_to_start: bool) -> list[int]:
        m = len(targets)
        if m > MAX_TARGETS:
            raise ValueError(f"HeldKarpSolver supports at most {MAX_TARGETS} targets, got {m}")
        if m == 1:
            return [start, targets[0]]

        idx = np.asarray(targets)
        dist = self._matrix[np.ix_(idx, idx)]  # dist[i, j]: target i -> target j
        from_start = self._matrix[start, idx]
        to_start = self._matrix[idx, start]

        n_masks = 1 << m
        dp = np.full((n_masks, m), np.inf, dtype=np.float64)
        parent = np.full((n_masks, m), -1, dtype=np.int8)
        singles = 1 << np.arange(m)
        dp[singles, np.arange(m)] = from_start

        masks = np.arange(n_masks, dtype=np.int64)
        popcount = np.zeros(n_masks, dtype=np.int8)
        for j in range(m):
            popcount += ((masks >> j) & 1).astype(np.int8)

        for size in range(2, m + 1):
            layer = masks[popcount == size]
            for j in range(m):
                with_j = layer[((layer >> j) & 1) == 1]
                prev = with_j ^ (1 << j)
                # cand[r, i] = dp[prev_r, i] + dist[i, j]; inf where i is not in prev_r (incl. i == j).
                cand = dp[prev] + dist[:, j]
                best = cand.argmin(axis=1)
                dp[with_j, j] = cand[np.arange(len(with_j)), best]
                parent[with_j, j] = best

        full = n_masks - 1
        final = dp[full] + to_start if back_to_start else dp[full]
        last = int(final.argmin())

        order: list[int] = []
        mask = full
        while last != -1:
            order.append(targets[last])
            mask, last = mask ^ (1 << last), int(parent[mask, last])
        order.reverse()
        return [start, *order]
