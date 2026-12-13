"""Tests of the Held–Karp exact TSP solver."""

from __future__ import annotations

import itertools
import random
import time

import numpy as np
import pytest

from src.utils.algo.ISolver import City, tour_length
from src.utils.algo.tsp.held_karp import HeldKarpSolver


def _random_cities(rng: random.Random, n: int) -> list[City]:
    return [(f"c{i}", rng.randint(0, 50), rng.randint(0, 50)) for i in range(n)]


def _brute_force(solver: HeldKarpSolver, start: int, back_to_start: bool) -> float:
    matrix = solver.distances
    others = [i for i in range(len(solver.cities)) if i != start]
    best = float("inf")
    for perm in itertools.permutations(others):
        order = [start, *perm, start] if back_to_start else [start, *perm]
        best = min(best, tour_length(matrix, order))
    return best


def _check_path(result_path: tuple[str, ...], cities: list[City], start: int, back: bool) -> None:
    names = [c[0] for c in cities]
    assert result_path[0] == names[start]
    body = result_path[:-1] if back else result_path
    if back:
        assert result_path[-1] == names[start]
    assert sorted(body) == sorted(names)


@pytest.mark.parametrize("back_to_start", [False, True])
@pytest.mark.parametrize("instance", range(20))
def test_matches_brute_force(instance: int, back_to_start: bool) -> None:
    rng = random.Random(1000 + instance)
    m = 1 + instance % 8  # targets 1..8
    cities = _random_cities(rng, m + 1)
    start = rng.randrange(m + 1)
    solver = HeldKarpSolver(cities)
    result = solver.solve(start_index=start, back_to_start=back_to_start)
    _check_path(result.path, cities, start, back_to_start)
    assert result.distance == pytest.approx(_brute_force(solver, start, back_to_start))


def test_start_index_and_visited() -> None:
    rng = random.Random(42)
    cities = _random_cities(rng, 9)
    visited = {"c1", "c6"}
    result = HeldKarpSolver(cities).solve(start_index=3, back_to_start=False, visited=visited)
    assert result.path[0] == "c3"
    expected = {c[0] for c in cities} - visited
    assert len(result.path) == len(expected)
    assert set(result.path) == expected

    closed = HeldKarpSolver(cities).solve(start_index=3, back_to_start=True, visited=visited)
    assert closed.path[0] == closed.path[-1] == "c3"
    assert set(closed.path[:-1]) == expected and len(closed.path) == len(expected) + 1


def test_single_target() -> None:
    cities: list[City] = [("a", 0, 0), ("b", 3, 4)]
    assert HeldKarpSolver(cities).solve().path == ("a", "b")
    closed = HeldKarpSolver(cities).solve(back_to_start=True)
    assert closed.path == ("a", "b", "a")
    assert closed.distance == pytest.approx(10.0)


def test_collinear_cities() -> None:
    cities: list[City] = [("s", 0, 0), ("d", 7, 0), ("b", 2, 0), ("a", 1, 0), ("c", 5, 0)]
    result = HeldKarpSolver(cities).solve(start_index=0)
    assert result.path == ("s", "a", "b", "c", "d")
    assert result.distance == pytest.approx(7.0)
    closed = HeldKarpSolver(cities).solve(start_index=0, back_to_start=True)
    assert closed.distance == pytest.approx(14.0)


def test_duplicate_coordinates() -> None:
    cities: list[City] = [("s", 0, 0), ("a", 3, 4), ("b", 3, 4), ("c", 0, 0), ("d", 3, 4)]
    for back in (False, True):
        solver = HeldKarpSolver(cities)
        result = solver.solve(back_to_start=back)
        _check_path(result.path, cities, 0, back)
        assert result.distance == pytest.approx(_brute_force(solver, 0, back))
        assert result.distance == pytest.approx(10.0 if back else 5.0)


def test_too_many_targets_raises() -> None:
    cities = _random_cities(random.Random(7), 22)
    with pytest.raises(ValueError, match="at most 20"):
        HeldKarpSolver(cities).solve()


def test_timing_m14() -> None:
    cities = _random_cities(random.Random(3), 15)
    solver = HeldKarpSolver(cities)
    t0 = time.perf_counter()
    result = solver.solve(back_to_start=True)
    assert time.perf_counter() - t0 < 3.0
    _check_path(result.path, cities, 0, True)


def test_custom_matrix_changes_the_optimum() -> None:
    """A grid metric (e.g. walls) can make the Euclidean-optimal order wrong."""
    from src.utils.algo.tsp import solve_tsp

    cities = [("s", 0, 0), ("a", 1, 0), ("b", 2, 0)]
    # Pretend a wall makes s->a very long, while s->b->a is cheap.
    matrix = np.array([[0, 10, 2], [10, 0, 1], [2, 1, 0]], dtype=float)
    assert solve_tsp(cities).path == ("s", "a", "b")
    assert solve_tsp(cities, matrix=matrix).path == ("s", "b", "a")
    with pytest.raises(ValueError, match="symmetric"):
        solve_tsp(cities, matrix=np.array([[0, 1, 2], [3, 0, 1], [2, 1, 0]], dtype=float))
    with pytest.raises(ValueError, match="finite"):
        solve_tsp(cities, matrix=np.array([[0, np.inf, 2], [np.inf, 0, 1], [2, 1, 0]]))
