"""The race bot: visit every checkpoint, then go back to START.

- :class:`RaceRoute` / :func:`plan_route`: the order of the checkpoints (pure, no network).
- :class:`RunnerAgent`: the pytactx agent; it follows the checkpoints in the arena order.
  :class:`~src.bot_de_course.smart_runner.SmartRunner` follows the shortest tour instead.

The behaviour itself lives in :mod:`src.bot_de_course.state_machine_config`.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from config import Settings
from src.bot_de_course.state_machine_config import Navigator, TurnMode
from src.utils.algo.ISolver import City, ISolver
from src.utils.algo.tsp import solve_tsp
from src.utils.mapping.arrays import grid_distance_matrix
from src.utils.pytactx.generic_agents import TargetAgent
from src.utils.pytactx.pytactx_utils import WrongArenaRunnerException, cities_from_game_dict, wait_connection

__all__ = ["START", "RaceRoute", "RunnerAgent", "plan_route"]

_log = logging.getLogger(__name__)

START = "START"
Grid = Sequence[Sequence[int]]


@dataclass(frozen=True)
class RaceRoute:
    """A closed tour: ``cities[0]`` and ``cities[-1]`` are START, every other checkpoint once in between."""

    cities: tuple[City, ...]
    distance: float
    """Length of the tour (grid moves when planned on a known map, Euclidean otherwise)."""

    def __post_init__(self) -> None:
        if len(self.cities) < 2 or self.cities[0] != self.cities[-1]:
            raise ValueError(f"a race route must start and end on the same checkpoint: {self.cities}")

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(c[0] for c in self.cities)

    @classmethod
    def in_order(cls, checkpoints: Sequence[City]) -> RaceRoute:
        """Checkpoints in the given order (START first), then back to START. Distance is Euclidean."""
        start = _start_index(checkpoints)
        ordered = (checkpoints[start], *(c for i, c in enumerate(checkpoints) if i != start), checkpoints[start])
        dist = sum(((a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5 for a, b in itertools.pairwise(ordered))
        return cls(ordered, dist)

    def next_target(self, checked: Sequence[str], rank: int) -> City | None:
        """First checkpoint of the tour still to reach; None once the race is finished (``rank > 0``).

        Checkpoints already in ``checked`` (e.g. crossed on the way) are skipped. The final START only
        counts once the arena ranked us: it may have been checked earlier by walking over it.
        """
        if rank > 0:
            return None
        for city in self.cities[1:-1]:
            if city[0] not in checked:
                return city
        return self.cities[-1]


def _start_index(checkpoints: Sequence[City]) -> int:
    if not checkpoints:
        raise WrongArenaRunnerException("the arena has no checkpoints (not a race arena?)")
    names = [c[0] for c in checkpoints]
    return names.index(START) if START in names else 0


def plan_route(
    checkpoints: Sequence[City],
    grid: Grid | None = None,
    solver: type[ISolver] | None = None,
) -> RaceRoute:
    """Shortest closed tour from START through every checkpoint.

    :param grid: the arena map (``grid[y][x]``, 1 = wall). Distances are then grid path lengths (BFS);
        without a map they are Euclidean.
    :param solver: a TSP solver class; default :func:`solve_tsp` (exact Held–Karp up to 13 checkpoints).
    :raises WrongArenaRunnerException: if there are no checkpoints.
    :raises UnreachableCheckpointError: if a checkpoint cannot be reached on ``grid``.
    :raises ValueError: if ``solver`` refuses the instance size.
    """
    start = _start_index(checkpoints)
    if len(checkpoints) == 1:
        return RaceRoute((checkpoints[0], checkpoints[0]), 0.0)
    matrix = grid_distance_matrix(grid, checkpoints) if grid else None
    if solver is None:
        result = solve_tsp(checkpoints, start_index=start, back_to_start=True, matrix=matrix)
    else:
        result = solver(checkpoints, matrix=matrix).solve(start_index=start, back_to_start=True)
    by_name = {c[0]: c for c in checkpoints}
    route = RaceRoute(tuple(by_name[n] for n in result.path), float(result.distance))
    _log.info("route %s, length %.1f (%s distances, solver %s)", route.names, route.distance,
              "grid" if matrix is not None else "euclidean", solver.__name__ if solver else "auto")
    return route


class RunnerAgent(TargetAgent):
    """Race agent following the checkpoints in the arena order (see :class:`SmartRunner` for the shortest tour).

    Drive it with :func:`~src.bot_de_course.state_machine_config.build_state_machine`::

        agent = RunnerAgent(settings=Settings.from_env())
        agent.set_state_machine(build_state_machine())
        agent.go()   # returns when the race is finished (agent.rank > 0)
    """

    def __init__(
        self,
        id: str | None = None,
        settings: Settings | None = None,
        *,
        turn_mode: TurnMode = TurnMode.COMBINED,
        wait_arena: bool = True,
    ) -> None:
        """
        :param id: player name; overrides ``settings.robot_id``.
        :param settings: connection settings; default :meth:`Settings.from_env`.
        :param turn_mode: how to turn between legs (default: turn and move in the same request).
        :raises TimeoutError: if the arena state never arrives.
        :raises WrongArenaRunnerException: if the arena has no checkpoints.
        """
        self.turn_mode = turn_mode
        self._route: RaceRoute | None = None
        super().__init__(id, settings, wait_arena=wait_arena)
        wait_connection(self)
        self._checkpoints: list[City] = cities_from_game_dict(self.game)
        if not self._checkpoints:
            raise WrongArenaRunnerException(f"arena {self.settings.arena!r} has no checkpoints")
        grid = self.known_grid
        self.navigator = Navigator(grid) if grid else Navigator.open_grid(self.gridColumns, self.gridRows)
        self.init_path()

    @property
    def known_grid(self) -> Grid | None:
        """The arena map if the arena sent one, else None (unknown map)."""
        grid = self.game.get("map")
        return grid if grid and grid[0] else None

    @property
    def route(self) -> RaceRoute:
        """The tour being followed (set by :meth:`init_path`)."""
        if self._route is None:
            raise RuntimeError("init_path() was not called")
        return self._route

    def init_path(self) -> None:
        """Follow the checkpoints in the arena order."""
        self._route = RaceRoute.in_order(self._checkpoints)
        _log.info("route (arena order): %s", self._route.names)

    @property
    def next_action(self) -> City | None:
        """The next checkpoint to reach, from the arena's ``checked`` list and ``rank`` (no side effect)."""
        return self.route.next_target(self.checked, self.rank)
