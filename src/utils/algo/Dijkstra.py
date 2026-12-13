"""Shortest paths on a 4-connected grid.

The grid is indexed ``grid[y][x]`` (``x`` = column, ``y`` = row, origin top-left), see
``docs/CONTRACTS.md``. Every move to an orthogonal neighbour costs 1.

:meth:`PathFinder.find_path` runs A* with the Manhattan distance as heuristic ``h``. On a
4-connected grid with unit costs the Manhattan distance never overestimates the remaining
cost (it is *admissible*) and satisfies ``h(a) <= 1 + h(b)`` for neighbours (it is
*consistent*), so A* returns a shortest path while usually expanding far fewer cells than an
uninformed search. Dijkstra's algorithm is exactly A* with ``h = 0``; with unit costs it
degenerates into a breadth-first search, which is what :meth:`PathFinder.distance_map` uses to
compute distances to every reachable cell.

The module keeps its historical name (``Dijkstra.py``) because other modules import
``PathFinder`` from here.
"""

from __future__ import annotations

import heapq
import logging
from collections import deque
from collections.abc import Callable, Collection, Iterator, Sequence
from itertools import count

_log = logging.getLogger(__name__)

Coord = tuple[int, int]
"""A grid cell as ``(x, y)``."""

_BLOCKED_VALUES = (1, "#")
_DELTAS: tuple[Coord, ...] = ((1, 0), (0, -1), (-1, 0), (0, 1))  # E, N, W, S


class NoPathError(Exception):
    """No path exists between two cells.

    Not raised by :meth:`PathFinder.find_path` (which returns ``None``); intended for callers
    that require a path.
    """


def _default_blocked(value: object) -> bool:
    return value in _BLOCKED_VALUES


def manhattan(a: Coord, b: Coord) -> int:
    """Manhattan distance between two cells."""
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


class PathFinder:
    """Path finding on a rectangular grid indexed ``grid[y][x]``.

    :param grid: rows of cell values; all rows must have the same length.
    :param blocked: predicate telling whether a cell value is a wall. Defaults to
        ``value in (1, "#")``.
    :raises ValueError: if the rows do not all have the same length.
    """

    def __init__(
        self,
        grid: Sequence[Sequence[int | str]],
        blocked: Callable[[object], bool] | None = None,
    ) -> None:
        self.grid = grid
        self.height = len(grid)
        self.width = len(grid[0]) if self.height else 0
        if any(len(row) != self.width for row in grid):
            raise ValueError("grid rows must all have the same length")
        self._blocked = blocked if blocked is not None else _default_blocked

    # ------------------------------------------------------------------ helpers
    def in_bounds(self, cell: Coord) -> bool:
        """True if ``cell`` lies inside the grid."""
        x, y = cell
        return 0 <= x < self.width and 0 <= y < self.height

    def is_blocked(self, cell: Coord) -> bool:
        """True if ``cell`` (assumed in bounds) is a wall."""
        x, y = cell
        return bool(self._blocked(self.grid[y][x]))

    def _check_in_bounds(self, cell: Coord, name: str) -> None:
        if not self.in_bounds(cell):
            raise ValueError(f"{name} {cell} is outside the {self.width}x{self.height} grid")

    # --------------------------------------------------------------- public API
    def neighbors(self, cell: Coord) -> Iterator[Coord]:
        """Yield the 4-connected neighbours of ``cell`` that are in bounds and not blocked."""
        x, y = cell
        for dx, dy in _DELTAS:
            nxt = (x + dx, y + dy)
            if self.in_bounds(nxt) and not self.is_blocked(nxt):
                yield nxt

    def find_path(
        self,
        start: Coord,
        goal: Coord,
        extra_blocked: Collection[Coord] = (),
    ) -> list[Coord] | None:
        """Shortest path from ``start`` to ``goal`` with A* (Manhattan heuristic).

        :param start: starting cell; may itself be blocked (the agent is standing there).
        :param goal: target cell; must be free.
        :param extra_blocked: additional cells treated as walls (e.g. other bots), except
            ``goal`` itself.
        :returns: ``[start, ..., goal]``; ``[start]`` if ``start == goal``; ``None`` when the
            goal is unreachable (a normal outcome).
        :raises ValueError: if ``start`` or ``goal`` is out of bounds, or ``goal`` is blocked.
        """
        start = (start[0], start[1])
        goal = (goal[0], goal[1])
        self._check_in_bounds(start, "start")
        self._check_in_bounds(goal, "goal")
        if self.is_blocked(goal):
            raise ValueError(f"goal {goal} is blocked")
        if start == goal:
            return [start]

        avoid = set(extra_blocked)
        avoid.discard(goal)

        tie = count()
        g: dict[Coord, int] = {start: 0}
        came_from: dict[Coord, Coord] = {}
        closed: set[Coord] = set()
        # (f, h, tie, g, cell): smaller h first on equal f, then FIFO via the counter.
        h0 = manhattan(start, goal)
        heap: list[tuple[int, int, int, int, Coord]] = [(h0, h0, next(tie), 0, start)]

        while heap:
            _, _, _, cost, cell = heapq.heappop(heap)
            if cell in closed or cost > g[cell]:
                continue  # stale entry (lazy deletion)
            if cell == goal:
                return self._reconstruct(came_from, goal)
            closed.add(cell)
            new_cost = cost + 1
            for nxt in self.neighbors(cell):
                if nxt in avoid or nxt in closed:
                    continue
                if new_cost < g.get(nxt, new_cost + 1):
                    g[nxt] = new_cost
                    came_from[nxt] = cell
                    h = manhattan(nxt, goal)
                    heapq.heappush(heap, (new_cost + h, h, next(tie), new_cost, nxt))

        _log.debug("no path from %s to %s", start, goal)
        return None

    def distance_map(self, start: Coord) -> dict[Coord, int]:
        """BFS distances from ``start`` to every reachable cell (``start`` maps to 0).

        :raises ValueError: if ``start`` is out of bounds.
        """
        start = (start[0], start[1])
        self._check_in_bounds(start, "start")
        dist: dict[Coord, int] = {start: 0}
        queue: deque[Coord] = deque([start])
        while queue:
            cell = queue.popleft()
            d = dist[cell] + 1
            for nxt in self.neighbors(cell):
                if nxt not in dist:
                    dist[nxt] = d
                    queue.append(nxt)
        return dist

    def solve(self, start: Coord, end: Coord) -> list[Coord] | None:
        """Backward-compatible alias of :meth:`find_path`."""
        return self.find_path(start, end)

    @staticmethod
    def _reconstruct(came_from: dict[Coord, Coord], goal: Coord) -> list[Coord]:
        path = [goal]
        while path[-1] in came_from:
            path.append(came_from[path[-1]])
        path.reverse()
        return path
