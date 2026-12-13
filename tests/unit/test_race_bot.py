"""Race bot without MQTT: the real states drive a fake agent that plays directly on :class:`arena.engine.Arena`."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from arena.engine import Arena, ArenaConfig, Mode
from src.bot_de_course.runner_agent import RaceRoute, plan_route
from src.bot_de_course.state_machine_config import (
    STILL_LIMIT,
    DeliverState,
    FinishedState,
    Navigator,
    OrientateState,
    RunnerContext,
    TurnMode,
    build_state_machine,
)
from src.utils.algo.ISolver import City
from src.utils.algo.tsp.bruteforce import BruteForceSolver
from src.utils.mapping.arrays import UnreachableCheckpointError, grid_distance_matrix
from src.utils.pytactx.pytactx_utils import (
    UnknownCityError,
    cities_from_game_dict,
    get_city_tuple,
    get_logging_level,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_log = logging.getLogger(__name__)
_STATE_KEYS = ("x", "y", "dir", "checked", "lastChecked", "rank", "nCollision")


class FakeRunner:
    """Implements :class:`RunnerContext` on top of an :class:`Arena`: one ``update()`` = decide, send, one tick.

    This is the order of the real agent: ``StateAgent._onUpdated`` runs the state machine, then pytactx flushes
    the requests, and the arena answers with the state of the next tick.
    """

    def __init__(
        self,
        arena: Arena,
        turn_mode: TurnMode = TurnMode.COMBINED,
        player_id: str = "runner",
        sync_map: bool = True,
    ) -> None:
        self.arena = arena
        self.player_id = player_id
        self.turn_mode = turn_mode
        self.sync_map = sync_map
        self.stopped = False
        self.finish_tick: int | None = None
        self.requests: list[dict[str, Any]] = []
        self._pending: dict[str, Any] = {}
        self._target: City | None = None
        arena.add_player(player_id)
        self.map = arena.grid
        self._sync()
        self.route = plan_route(cities_from_game_dict(arena.arena_state()), self.map)
        self.navigator = Navigator(self.map)
        self.machine = build_state_machine()
        self.machine.set_context(self)

    # RunnerContext ------------------------------------------------------------------------------
    @property
    def current_target(self) -> City | None:
        return self._target

    def set_target(self, target: City) -> None:
        self._target = target

    @property
    def next_action(self) -> City | None:
        return self.route.next_target(self.checked, self.rank)

    def moveTowards(self, x: int, y: int) -> None:
        if (x, y) != (self.x, self.y):  # like pytactx
            self._pending.update(x=x, y=y)

    def lookAt(self, dir: int) -> None:
        self._pending["dir"] = dir

    def stop(self) -> None:
        self.stopped = True

    # simulation ---------------------------------------------------------------------------------
    def _sync(self) -> None:
        state = self.arena.player_state(self.player_id)
        for key in _STATE_KEYS:
            setattr(self, key, state[key])
        if self.sync_map:
            self.map = self.arena.grid
        if self.rank > 0 and self.finish_tick is None:
            self.finish_tick = self.arena.tick_count

    def update(self) -> None:
        self.machine.handle()
        if self._pending:
            self.requests.append(self._pending)
            self.arena.handle_request(self.player_id, self._pending)
            self._pending = {}
        self.arena.tick()
        self._sync()

    def run(self, max_ticks: int = 3000) -> int:
        """Update until the agent stops itself; return the tick at which the race was finished."""
        while not self.stopped:
            assert self.arena.tick_count < max_ticks, f"not finished after {max_ticks} ticks (checked {self.checked})"
            self.update()
        assert self.finish_tick is not None
        return self.finish_tick


def race_arena(columns: int = 12, rows: int = 12, checkpoints: int = 5, walls: float = 0.0, seed: int = 3) -> Arena:
    return Arena(ArenaConfig(mode=Mode.RACE, columns=columns, rows=rows, n_checkpoints=checkpoints,
                             wall_density=walls, seed=seed))


def assert_finished(agent: FakeRunner) -> None:
    names = set(agent.arena.checkpoints)
    assert agent.rank == 1
    assert isinstance(agent.machine.actual_state, FinishedState)
    assert sorted(agent.checked) == sorted(names)  # every checkpoint, each one once


# ------------------------------------------------------------------------------------------------ races
def test_fake_agent_implements_the_protocol() -> None:
    assert isinstance(FakeRunner(race_arena()), RunnerContext)


def test_finishes_on_an_open_map() -> None:
    agent = FakeRunner(race_arena())
    ticks = agent.run()
    assert_finished(agent)
    # Turns are free (sent with the move), so the race takes exactly the length of the optimal tour.
    assert ticks == agent.route.distance


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_finishes_on_a_map_with_walls_close_to_the_optimum(seed: int) -> None:
    agent = FakeRunner(race_arena(columns=20, rows=20, checkpoints=8, walls=0.2, seed=seed))
    optimum = agent.route.distance  # exact Held-Karp on grid distances: a lower bound of the ticks
    ticks = agent.run()
    assert_finished(agent)
    assert optimum <= ticks <= optimum + 2
    assert agent.nCollision == 0


def test_turn_modes_ticks() -> None:
    """Measure ticks to finish with each way of turning; COMBINED (turn sent with the move) must be the best."""
    results: dict[TurnMode, int] = {}
    requests: dict[TurnMode, int] = {}
    for mode in TurnMode:
        agent = FakeRunner(race_arena(columns=20, rows=20, checkpoints=8, walls=0.2, seed=5), turn_mode=mode)
        results[mode] = agent.run()
        requests[mode] = len(agent.requests)
        assert_finished(agent)
    _log.warning("ticks to finish per turn mode: %s; requests: %s (optimum %s)",
                 {m.value: t for m, t in results.items()}, {m.value: r for m, r in requests.items()},
                 agent.route.distance)
    assert results[TurnMode.COMBINED] == agent.route.distance
    assert results[TurnMode.COMBINED] < results[TurnMode.NONE]
    assert results[TurnMode.COMBINED] < results[TurnMode.SEPARATE]


def test_unstuck_when_start_is_the_only_checkpoint() -> None:
    agent = FakeRunner(race_arena(checkpoints=0))
    ticks = agent.run()
    assert_finished(agent)
    assert ticks == 2  # one step aside, one step back


def test_replans_after_an_injected_wall() -> None:
    """A wall appears in front of the agent; the map it knows is not updated, so it must learn from the collision."""
    arena = race_arena(columns=12, rows=12, checkpoints=3, seed=11)
    agent = FakeRunner(arena, sync_map=False)
    wall = None
    for _ in range(200):
        agent.update()
        leg = agent.navigator.leg
        if isinstance(agent.machine.actual_state, DeliverState) and leg is not None:
            dx, dy = leg.direction.get_coords_delta()
            ahead = (agent.x + 2 * dx, agent.y + 2 * dy)
            remaining = abs(leg.end[0] - agent.x) + abs(leg.end[1] - agent.y)
            if remaining >= 3 and ahead not in {(c["x"], c["y"]) for c in arena.checkpoints.values()}:
                arena.set_wall(*ahead)
                wall = ahead
                break
    assert wall is not None, "no leg long enough to inject a wall"
    agent.run()
    assert_finished(agent)
    assert agent.nCollision == 1  # learnt the wall at the first collision
    assert not agent.navigator.is_free(wall)


def test_replans_when_not_moving() -> None:
    """Lost requests: after STILL_LIMIT updates without progress the agent plans again and re-sends."""
    agent = FakeRunner(race_arena())
    start = (agent.x, agent.y)
    for _ in range(STILL_LIMIT + 2):  # every request is lost
        agent.machine.handle()
        agent._pending = {}
        agent.arena.tick()
        agent._sync()
    assert (agent.x, agent.y) == start
    assert agent.machine.history.count(OrientateState) >= 2  # went back to ORIENTATE to plan again
    agent.run()
    assert_finished(agent)


# ------------------------------------------------------------------------------------------------ route
def test_grid_distance_matrix_uses_path_lengths() -> None:
    grid = [
        [0, 0, 0],
        [1, 1, 0],
        [0, 0, 0],
    ]
    matrix = grid_distance_matrix(grid, [("A", 0, 0), ("B", 0, 2), ("C", 2, 2)])
    assert matrix.tolist() == [[0, 6, 4], [6, 0, 2], [4, 2, 0]]


def test_grid_distance_matrix_rejects_unreachable_checkpoints() -> None:
    grid = [[0, 1, 0]]
    with pytest.raises(UnreachableCheckpointError, match="'B'"):
        grid_distance_matrix(grid, [("A", 0, 0), ("B", 2, 0)])
    with pytest.raises(UnreachableCheckpointError, match="outside"):
        grid_distance_matrix(grid, [("A", 0, 0), ("B", 5, 0)])
    with pytest.raises(UnreachableCheckpointError):
        plan_route([("START", 0, 0), ("1", 2, 0)], grid)


def test_plan_route_is_optimal_on_grid_distances() -> None:
    arena = race_arena(columns=15, rows=15, checkpoints=6, walls=0.25, seed=8)
    checkpoints = cities_from_game_dict(arena.arena_state())
    route = plan_route(checkpoints, arena.grid)
    assert route.names[0] == route.names[-1] == "START"
    assert sorted(route.names[1:-1]) == sorted(n for n, _, _ in checkpoints if n != "START")
    matrix = grid_distance_matrix(arena.grid, checkpoints)
    assert route.distance == BruteForceSolver(checkpoints, matrix=matrix).solve(0, back_to_start=True).distance
    euclidean = plan_route(checkpoints)  # unknown map
    assert euclidean.distance <= route.distance


def test_race_route_next_target() -> None:
    route = RaceRoute.in_order([("START", 0, 0), ("1", 3, 0), ("2", 3, 4)])
    assert route.names == ("START", "1", "2", "START")
    assert route.next_target([], 0) == ("1", 3, 0)
    assert route.next_target(["2"], 0) == ("1", 3, 0)  # crossed on the way: skipped later
    assert route.next_target(["2", "1"], 0) == ("START", 0, 0)
    assert route.next_target(["START", "1", "2"], 0) == ("START", 0, 0)  # START crossed earlier: still go back
    assert route.next_target(["1", "2", "START"], 1) is None
    with pytest.raises(ValueError):
        RaceRoute((("A", 0, 0), ("B", 1, 0)), 1.0)


def test_navigator_prefers_the_path_with_fewest_turns() -> None:
    nav = Navigator.open_grid(6, 6)
    path = nav.plan((0, 0), (3, 3), facing=0)
    assert len(path) == 7
    leg = nav.first_leg(path)
    assert leg.end == (3, 0) and leg.direction.value == 0 and leg.length == 3
    assert nav.first_leg(nav.plan((0, 0), (3, 3), facing=3)).end == (0, 3)  # facing south: go south first
    nav.block((1, 0))
    assert nav.first_leg(nav.plan((0, 0), (3, 0), facing=0)).direction.value == 3


def test_states_are_registered_with_transitions() -> None:
    machine = build_state_machine()
    assert isinstance(machine.actual_state, OrientateState)
    assert FinishedState.transitions == frozenset()


# ------------------------------------------------------------------------------------------------ utils
def test_pytactx_utils() -> None:
    assert get_logging_level(0) == logging.CRITICAL
    assert get_logging_level(4) == logging.DEBUG
    with pytest.raises(ValueError):
        get_logging_level(5)
    cities = cities_from_game_dict({"checkpoints": {"START": {"x": 1, "y": 2, "i": 0}, "1": {"x": 3, "y": 4, "i": 1}}})
    assert cities == [("START", 1, 2), ("1", 3, 4)]
    assert cities_from_game_dict({"checkpoints": {}}) == []
    assert get_city_tuple("1", cities) == ("1", 3, 4)
    with pytest.raises(UnknownCityError, match="'9'"):
        get_city_tuple("9", cities)


def test_race_cli_has_no_import_side_effects() -> None:
    code = (
        "import sys, race\n"
        "assert 'env' not in sys.modules and 'pytactx.env' not in sys.modules, 'pytactx.env imported'\n"
        "assert 'pyrobotx.client' not in sys.modules, 'pytactx imported (it runs pip at import)'\n"
        "assert race.solver_class('auto') is None\n"
        "for name in race.SOLVERS[1:]: assert race.solver_class(name).exact in (True, False)\n"
        "args = race.parse_args(['--solver', 'held-karp', '--id', 'r1', '--env', 'x.env'])\n"
        "assert (args.solver, args.robot_id, args.env_path) == ('held-karp', 'r1', 'x.env')\n"
    )
    subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, check=True, timeout=60)
