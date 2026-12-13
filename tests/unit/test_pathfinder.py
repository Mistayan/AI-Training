from __future__ import annotations

import random
from itertools import pairwise

import pytest

from src.utils.algo.Dijkstra import Coord, PathFinder


def _assert_valid_path(pf: PathFinder, path: list[Coord], start: Coord, goal: Coord) -> None:
    assert path[0] == start
    assert path[-1] == goal
    for a, b in pairwise(path):
        assert abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1
    for x, y in path[1:]:
        assert pf.in_bounds((x, y))
        assert not pf.is_blocked((x, y))


def test_open_grid_path_is_manhattan():
    grid = [[0] * 8 for _ in range(6)]
    pf = PathFinder(grid)
    start, goal = (1, 4), (6, 0)
    path = pf.find_path(start, goal)
    assert path is not None
    assert len(path) == abs(6 - 1) + abs(0 - 4) + 1
    _assert_valid_path(pf, path, start, goal)


def test_single_corridor_maze_exact_path():
    maze = [
        "S.#...",
        "#.#.#.",
        "#...#G",
    ]
    grid = [["#" if c == "#" else 0 for c in row] for row in maze]
    pf = PathFinder(grid)
    path = pf.find_path((0, 0), (5, 2))
    assert path == [
        (0, 0), (1, 0), (1, 1), (1, 2), (2, 2), (3, 2), (3, 1), (3, 0),
        (4, 0), (5, 0), (5, 1), (5, 2),
    ]


def test_unreachable_goal_returns_none():
    grid = [
        [0, 1, 0],
        [0, 1, 0],
        [0, 1, 0],
    ]
    assert PathFinder(grid).find_path((0, 0), (2, 2)) is None


def test_start_equals_goal():
    assert PathFinder([[0, 0], [0, 0]]).find_path((1, 0), (1, 0)) == [(1, 0)]


def test_blocked_start_is_allowed():
    grid = [[1, 0, 0]]
    assert PathFinder(grid).find_path((0, 0), (2, 0)) == [(0, 0), (1, 0), (2, 0)]


def test_extra_blocked_forces_detour():
    grid = [[0] * 3 for _ in range(3)]
    pf = PathFinder(grid)
    assert len(pf.find_path((0, 1), (2, 1))) == 3
    path = pf.find_path((0, 1), (2, 1), extra_blocked={(1, 1)})
    assert path is not None
    assert len(path) == 5
    assert (1, 1) not in path
    _assert_valid_path(pf, path, (0, 1), (2, 1))


def test_extra_blocked_goal_is_still_reachable():
    pf = PathFinder([[0, 0, 0]])
    assert pf.find_path((0, 0), (2, 0), extra_blocked=[(2, 0)]) == [(0, 0), (1, 0), (2, 0)]


@pytest.mark.parametrize(
    ("start", "goal"),
    [((-1, 0), (1, 1)), ((0, 0), (3, 0)), ((0, 0), (0, 2)), ((0, 2), (0, 0))],
)
def test_out_of_bounds_raises(start, goal):
    pf = PathFinder([[0, 0, 0], [0, 0, 0]])
    with pytest.raises(ValueError):
        pf.find_path(start, goal)


def test_blocked_goal_raises():
    pf = PathFinder([[0, "#", 0]])
    with pytest.raises(ValueError):
        pf.find_path((0, 0), (1, 0))


def test_find_path_agrees_with_distance_map_on_random_grids():
    rng = random.Random(1234)
    checked = 0
    for _ in range(50):
        rows, cols = rng.randint(3, 15), rng.randint(3, 15)
        grid = [[1 if rng.random() < 0.25 else 0 for _ in range(cols)] for _ in range(rows)]
        start = (rng.randrange(cols), rng.randrange(rows))
        grid[start[1]][start[0]] = 0
        pf = PathFinder(grid)
        dist = pf.distance_map(start)
        for goal in [(x, y) for y in range(rows) for x in range(cols) if grid[y][x] == 0]:
            path = pf.find_path(start, goal)
            if goal in dist:
                assert path is not None
                assert len(path) - 1 == dist[goal]
                _assert_valid_path(pf, path, start, goal)
                checked += 1
            else:
                assert path is None
    assert checked > 500


def test_non_square_grid_uses_grid_y_x():
    # 5 rows x 9 columns; a vertical wall at x = 4 with a gap at y = 4.
    grid = [[0] * 9 for _ in range(5)]
    for y in range(4):
        grid[y][4] = 1
    pf = PathFinder(grid)
    assert (pf.width, pf.height) == (9, 5)
    path = pf.find_path((0, 0), (8, 0))
    assert path is not None
    assert len(path) - 1 == 8 + 2 * 4
    assert (4, 4) in path
    _assert_valid_path(pf, path, (0, 0), (8, 0))
    assert pf.find_path((8, 4), (0, 4)) is not None
    with pytest.raises(ValueError):
        pf.find_path((0, 0), (4, 8))
    assert set(pf.neighbors((8, 4))) == {(7, 4), (8, 3)}


def test_distance_map_basic():
    pf = PathFinder([[0, 0], [1, 0]])
    assert pf.distance_map((0, 0)) == {(0, 0): 0, (1, 0): 1, (1, 1): 2}


def test_custom_blocked_predicate():
    pf = PathFinder([["x", ".", "."]], blocked=lambda v: v == "x")
    with pytest.raises(ValueError):
        pf.find_path((1, 0), (0, 0))
    assert pf.find_path((1, 0), (2, 0)) == [(1, 0), (2, 0)]


def test_solve_alias():
    grid = [[0, 0, 0], [1, 1, 0], [0, 0, 0]]
    pf = PathFinder(grid)
    assert pf.solve((0, 2), (0, 0)) == pf.find_path((0, 2), (0, 0))
    assert len(pf.solve((0, 2), (0, 0))) == 7
