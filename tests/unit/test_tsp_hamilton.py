"""Unit tests of :class:`HamiltonianSolver` (nearest neighbour + 2-opt + Or-opt)."""

from __future__ import annotations

import itertools
import random
import time

import pytest

from src.utils.algo.ISolver import City, distance_matrix, tour_length
from src.utils.algo.tsp.tsp_hamilton import HamiltonianSolver


def random_cities(n: int, seed: int, size: int = 100) -> list[City]:
    rng = random.Random(seed)
    return [(f"c{i}", rng.randint(0, size), rng.randint(0, size)) for i in range(n)]


def indices(cities: list[City], path: tuple[str, ...]) -> list[int]:
    names = [c[0] for c in cities]
    return [names.index(p) for p in path]


def nearest_neighbour_length(cities: list[City], start: int, back_to_start: bool) -> float:
    m = distance_matrix(cities)
    order = [start]
    free = set(range(len(cities))) - {start}
    while free:
        nxt = min(free, key=lambda j: (m[order[-1], j], j))
        order.append(nxt)
        free.remove(nxt)
    if back_to_start:
        order.append(start)
    return tour_length(m, order)


def exact_length(cities: list[City], start: int, back_to_start: bool) -> float:
    m = distance_matrix(cities)
    others = [i for i in range(len(cities)) if i != start]
    tail = [start] if back_to_start else []
    return min(tour_length(m, [start, *perm, *tail]) for perm in itertools.permutations(others))


@pytest.mark.parametrize("back_to_start", [False, True])
def test_valid_permutation_with_start_and_visited(back_to_start: bool) -> None:
    cities = random_cities(15, seed=1)
    visited = {"c2", "c7", "c11"}
    result = HamiltonianSolver(cities).solve(start_index=4, back_to_start=back_to_start, visited=visited)
    path = list(result.path)
    assert path[0] == "c4"
    if back_to_start:
        assert path[-1] == "c4"
        path = path[:-1]
    expected = {c[0] for c in cities} - visited
    assert len(path) == len(expected)
    assert set(path) == expected
    m = distance_matrix(cities)
    assert result.distance == pytest.approx(tour_length(m, indices(cities, result.path)))


@pytest.mark.parametrize("back_to_start", [False, True])
@pytest.mark.parametrize("seed", range(10))
def test_never_worse_than_nearest_neighbour(seed: int, back_to_start: bool) -> None:
    cities = random_cities(40, seed=seed)
    start = seed % len(cities)
    result = HamiltonianSolver(cities).solve(start_index=start, back_to_start=back_to_start)
    assert result.distance <= nearest_neighbour_length(cities, start, back_to_start) + 1e-9


@pytest.mark.parametrize("back_to_start", [False, True])
def test_close_to_exact_on_small_instances(back_to_start: bool) -> None:
    optimal = 0
    instances = 30
    for seed in range(instances):
        cities = random_cities(8, seed=100 + seed)
        start = seed % 8
        best = exact_length(cities, start, back_to_start)
        found = HamiltonianSolver(cities).solve(start_index=start, back_to_start=back_to_start).distance
        assert found >= best - 1e-9
        assert found <= best * 1.05 + 1e-9, f"seed {seed}: {found} vs optimum {best}"
        optimal += found <= best + 1e-9
    assert optimal >= instances * 0.8


@pytest.mark.parametrize("back_to_start", [False, True])
@pytest.mark.parametrize("seed", range(5))
def test_two_opt_locally_optimal(seed: int, back_to_start: bool) -> None:
    cities = random_cities(50, seed=200 + seed)
    m = distance_matrix(cities)
    result = HamiltonianSolver(cities).solve(start_index=3, back_to_start=back_to_start)
    order = indices(cities, result.path)
    if back_to_start:
        order = order[:-1]
    base = result.distance
    tail = [order[0]] if back_to_start else []
    for i in range(len(order) - 1):
        for j in range(i + 2, len(order)):
            cand = order[: i + 1] + order[i + 1 : j + 1][::-1] + order[j + 1 :]
            assert tour_length(m, cand + tail) >= base - 1e-9, (i, j)


@pytest.mark.parametrize("back_to_start", [False, True])
def test_200_cities_is_fast(back_to_start: bool) -> None:
    cities = random_cities(200, seed=7, size=1000)
    t0 = time.perf_counter()
    result = HamiltonianSolver(cities).solve(back_to_start=back_to_start)
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0
    assert len(set(result.path)) == 200
    assert result.distance <= nearest_neighbour_length(cities, 0, back_to_start)


@pytest.mark.parametrize("back_to_start", [False, True])
def test_one_target(back_to_start: bool) -> None:
    cities: list[City] = [("a", 0, 0), ("b", 3, 4)]
    result = HamiltonianSolver(cities).solve(start_index=1, back_to_start=back_to_start)
    assert result.path == (("b", "a", "b") if back_to_start else ("b", "a"))
    assert result.distance == pytest.approx(10.0 if back_to_start else 5.0)


def test_two_targets_open_picks_closest_first() -> None:
    cities: list[City] = [("s", 0, 0), ("far", 10, 0), ("near", 1, 0)]
    result = HamiltonianSolver(cities).solve()
    assert result.path == ("s", "near", "far")
    assert result.distance == pytest.approx(10.0)


def test_two_targets_closed() -> None:
    cities: list[City] = [("s", 0, 0), ("x", 3, 0), ("y", 0, 4)]
    result = HamiltonianSolver(cities).solve(back_to_start=True)
    assert result.path[0] == result.path[-1] == "s"
    assert set(result.path[1:3]) == {"x", "y"}
    assert result.distance == pytest.approx(12.0)


def test_open_path_tail_reversal_is_found() -> None:
    # NN goes s -> a -> far-right then must come back; best open path ends at the far point.
    cities: list[City] = [("s", 0, 0), ("a", 2, 0), ("b", -1, 0), ("c", 10, 0)]
    result = HamiltonianSolver(cities).solve()
    assert result.distance == pytest.approx(exact_length(cities, 0, False))


def test_max_passes_zero_returns_nearest_neighbour() -> None:
    cities = random_cities(30, seed=3)
    result = HamiltonianSolver(cities, max_passes=0).solve()
    assert result.distance == pytest.approx(nearest_neighbour_length(cities, 0, False))


def test_negative_max_passes_rejected() -> None:
    with pytest.raises(ValueError):
        HamiltonianSolver(random_cities(3, seed=0), max_passes=-1)
