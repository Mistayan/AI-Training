from __future__ import annotations

import itertools
import math
import random

import pytest

from src.utils.algo.ISolver import City, tour_length
from src.utils.algo.tsp.bruteforce import BruteForceSolver


def naive_best(cities: list[City], start: int, back: bool, visited: tuple[str, ...] = ()) -> float:
    """Full enumeration of all n! orders, keeping those starting at ``start``."""
    solver = BruteForceSolver(cities)
    matrix = solver.distances
    keep = [i for i, c in enumerate(cities) if i == start or c[0] not in visited]
    best = math.inf
    for perm in itertools.permutations(keep):
        if perm[0] != start:
            continue
        order = [*perm, start] if back else list(perm)
        best = min(best, tour_length(matrix, order))
    return best


SQUARE: list[City] = [("A", 0, 0), ("B", 2, 0), ("C", 2, 2), ("D", 0, 2), ("E", 1, 1)]


def test_exact_flag() -> None:
    assert BruteForceSolver.exact is True


def test_square_with_centre_closed() -> None:
    res = BruteForceSolver(SQUARE).solve(back_to_start=True)
    assert res.distance == pytest.approx(6 + 2 * math.sqrt(2))
    assert res.path[0] == res.path[-1] == "A"
    assert sorted(res.path[:-1]) == ["A", "B", "C", "D", "E"]


def test_square_with_centre_open() -> None:
    res = BruteForceSolver(SQUARE).solve(back_to_start=False)
    # A,B,C,E,D: 2 + 2 + sqrt2 + sqrt2 beats walking the border (6 + sqrt2).
    assert res.distance == pytest.approx(4 + 2 * math.sqrt(2))
    assert res.path[0] == "A" and len(res.path) == 5


def test_collinear_open_and_closed() -> None:
    cities: list[City] = [("M", 5, 0), ("L", 0, 0), ("R", 10, 0), ("Q", 3, 0)]
    open_res = BruteForceSolver(cities).solve(start_index=0)
    # from 5: go to 3, 0 then 10 => 2 + 3 + 10 = 15 ; or 10 then 3, 0 => 5 + 10 = 15
    assert open_res.distance == pytest.approx(15)
    closed = BruteForceSolver(cities).solve(start_index=0, back_to_start=True)
    assert closed.distance == pytest.approx(20)
    assert closed.path[-1] == "M"


def test_single_target_and_no_target() -> None:
    cities: list[City] = [("A", 0, 0), ("B", 3, 4)]
    assert BruteForceSolver(cities).solve(back_to_start=True).distance == pytest.approx(10)
    res = BruteForceSolver(cities).solve(visited=["B"])
    assert res.path == ("A",) and res.distance == 0


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("back", [False, True])
def test_matches_naive_enumeration(seed: int, back: bool) -> None:
    rng = random.Random(seed)
    m = rng.randint(2, 7)
    cities: list[City] = [(f"c{i}", rng.randint(0, 50), rng.randint(0, 50)) for i in range(m)]
    start = rng.randrange(m)
    res = BruteForceSolver(cities).solve(start_index=start, back_to_start=back)
    assert res.distance == pytest.approx(naive_best(cities, start, back))
    assert res.path[0] == cities[start][0]


def test_start_index_and_visited() -> None:
    rng = random.Random(42)
    cities: list[City] = [(f"c{i}", rng.randint(0, 30), rng.randint(0, 30)) for i in range(7)]
    visited = ("c1", "c4", "c2")  # c2 is the start: must not be skipped
    for back in (False, True):
        res = BruteForceSolver(cities).solve(start_index=2, back_to_start=back, visited=visited)
        assert res.path[0] == "c2"
        assert set(res.path) == {"c0", "c2", "c3", "c5", "c6"}
        assert "c1" not in res.path and "c4" not in res.path
        assert res.distance == pytest.approx(naive_best(cities, 2, back, visited))


def test_too_many_targets_raises() -> None:
    cities: list[City] = [(f"c{i}", i, i * i % 7) for i in range(12)]  # 11 targets
    with pytest.raises(ValueError, match="HeldKarpSolver"):
        BruteForceSolver(cities).solve()


def test_legacy_alias() -> None:
    from src.utils.algo.tsp.bruteforce import TSP

    assert TSP is BruteForceSolver
