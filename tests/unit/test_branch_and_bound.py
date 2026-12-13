"""Tests of the exact branch-and-bound TSP solver."""

from __future__ import annotations

import itertools
import math
import random
import time

import numpy as np
import pytest

from src.utils.algo.ISolver import City, distance_matrix, tour_length
from src.utils.algo.tsp.optimized_bruteforce import BranchAndBoundSolver


def random_cities(rng: random.Random, n: int, size: int = 100) -> list[City]:
    return [(f"c{i}", rng.randint(0, size), rng.randint(0, size)) for i in range(n)]


def reference_distance(matrix: np.ndarray, start: int, targets: list[int], back: bool) -> float:
    best = math.inf
    for perm in itertools.permutations(targets):
        order = [start, *perm, start] if back else [start, *perm]
        best = min(best, tour_length(matrix, order))
    return best


def held_karp_distance(matrix: np.ndarray, start: int, targets: list[int], back: bool) -> float:
    """Plain dict-based Held-Karp DP: cost[(mask, j)] = shortest start -> ... -> targets[j] covering mask."""
    m = len(targets)
    cost: dict[tuple[int, int], float] = {(1 << j, j): matrix[start, targets[j]] for j in range(m)}
    for size in range(2, m + 1):
        for subset in itertools.combinations(range(m), size):
            mask = sum(1 << j for j in subset)
            for j in subset:
                prev_mask = mask & ~(1 << j)
                cost[(mask, j)] = min(
                    cost[(prev_mask, k)] + matrix[targets[k], targets[j]] for k in subset if k != j
                )
    full = (1 << m) - 1
    return min(cost[(full, j)] + (matrix[targets[j], start] if back else 0.0) for j in range(m))


@pytest.mark.parametrize("seed", range(25))
@pytest.mark.parametrize("back", [False, True])
def test_matches_permutation_reference(seed: int, back: bool) -> None:
    rng = random.Random(seed)
    cities = random_cities(rng, rng.randint(2, 9))  # m = n - 1 <= 8
    solver = BranchAndBoundSolver(cities)
    result = solver.solve(back_to_start=back)
    matrix = distance_matrix(cities)
    expected = reference_distance(matrix, 0, list(range(1, len(cities))), back)
    assert result.distance == pytest.approx(expected)
    assert result.path[0] == "c0"
    assert len(result.path) == len(cities) + (1 if back else 0)
    if back:
        assert result.path[-1] == "c0"


@pytest.mark.parametrize("back", [False, True])
def test_start_index_and_visited(back: bool) -> None:
    rng = random.Random(123)
    cities = random_cities(rng, 9)
    solver = BranchAndBoundSolver(cities)
    visited = {"c1", "c5"}
    result = solver.solve(start_index=3, back_to_start=back, visited=visited)
    assert result.path[0] == "c3"
    assert not visited & set(result.path)
    names = [c[0] for c in cities]
    targets = [i for i, name in enumerate(names) if i != 3 and name not in visited]
    expected = reference_distance(distance_matrix(cities), 3, targets, back)
    assert result.distance == pytest.approx(expected)
    assert set(result.path) == {names[i] for i in targets} | {"c3"}


@pytest.mark.parametrize("back", [False, True])
def test_m14_matches_held_karp_quickly(back: bool) -> None:
    rng = random.Random(2026)
    cities = random_cities(rng, 15)
    solver = BranchAndBoundSolver(cities)
    t0 = time.perf_counter()
    result = solver.solve(back_to_start=back)
    elapsed = time.perf_counter() - t0
    assert elapsed < 10.0
    expected = held_karp_distance(distance_matrix(cities), 0, list(range(1, 15)), back)
    assert result.distance == pytest.approx(expected)


@pytest.mark.parametrize("back", [False, True])
def test_single_target(back: bool) -> None:
    result = BranchAndBoundSolver([("a", 0, 0), ("b", 3, 4)]).solve(back_to_start=back)
    assert result.path == (("a", "b", "a") if back else ("a", "b"))
    assert result.distance == pytest.approx(10.0 if back else 5.0)


@pytest.mark.parametrize("back", [False, True])
def test_duplicate_coordinates(back: bool) -> None:
    cities = [("a", 0, 0), ("b", 5, 5), ("c", 5, 5), ("d", 0, 0), ("e", 10, 0)]
    result = BranchAndBoundSolver(cities).solve(back_to_start=back)
    expected = reference_distance(distance_matrix(cities), 0, [1, 2, 3, 4], back)
    assert result.distance == pytest.approx(expected)


@pytest.mark.parametrize("back", [False, True])
def test_collinear_points(back: bool) -> None:
    cities = [("s", 3, 0), ("a", 0, 0), ("b", 1, 0), ("c", 7, 0), ("d", 5, 0), ("e", 9, 0)]
    result = BranchAndBoundSolver(cities).solve(back_to_start=back)
    # Open: go left to 0 then right to 9 (3 + 9); closed: span twice (18).
    assert result.distance == pytest.approx(18.0 if back else 12.0)


def test_single_city() -> None:
    result = BranchAndBoundSolver([("a", 1, 1)]).solve(back_to_start=True)
    assert result.path == ("a", "a")
    assert result.distance == 0.0


def test_too_many_targets_raises() -> None:
    cities = random_cities(random.Random(0), 27)
    with pytest.raises(ValueError):
        BranchAndBoundSolver(cities).solve()


def test_is_exact() -> None:
    assert BranchAndBoundSolver.exact is True
