"""Tests of the combat bot without MQTT: pure helpers, decision step, and the real states against the real engine."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import pytest

from arena.dummies import DummyBot
from arena.engine import Arena, ArenaConfig, Mode
from src.bot_de_combat.behavior.Behavior import (
    CombatState,
    DodgeState,
    FleeState,
    PatrolState,
    PursuitState,
    SearchState,
    aligned,
    apply_plan,
    build_state_machine,
    can_shoot,
    choose_plan,
    dodge_tile,
    first_in_line,
    flee_tile,
    line_of_fire,
    nearest,
    step,
    threats,
)
from src.bot_de_combat.training import Decision, heuristic_decision
from src.utils.pytactx.orientation import Orientation
from src.utils.state_machine import InvalidTransitionError

OPEN = [[0] * 10 for _ in range(10)]


def _grid_with_walls(*walls: tuple[int, int], size: int = 10) -> list[list[int]]:
    grid = [[0] * size for _ in range(size)]
    for x, y in walls:
        grid[y][x] = 1
    return grid


def _player(x: int, y: int, life: int = 100, ammo: int = 100, dir: int = 0) -> dict[str, Any]:
    return {"x": x, "y": y, "life": life, "ammo": ammo, "dir": dir}


# --- Pure helpers --------------------------------------------------------------------------------------------------


def test_alignment() -> None:
    assert aligned((1, 1), (1, 5))
    assert aligned((1, 1), (4, 1))
    assert not aligned((1, 1), (2, 2))
    assert not aligned((1, 1), (1, 1))


def test_line_of_fire_open_map_uses_grid_convention() -> None:
    assert line_of_fire(OPEN, (2, 5), (5, 5)) is Orientation.EAST
    assert line_of_fire(OPEN, (5, 5), (2, 5)) is Orientation.WEST
    assert line_of_fire(OPEN, (3, 5), (3, 1)) is Orientation.NORTH  # y grows to the south
    assert line_of_fire(OPEN, (3, 1), (3, 5)) is Orientation.SOUTH


def test_line_of_fire_range_and_alignment() -> None:
    assert line_of_fire(OPEN, (0, 0), (6, 0)) is Orientation.EAST
    assert line_of_fire(OPEN, (0, 0), (7, 0)) is None  # beyond fire range (6)
    assert line_of_fire(OPEN, (0, 0), (7, 0), fire_range=7) is Orientation.EAST
    assert line_of_fire(OPEN, (0, 0), (2, 1)) is None


def test_line_of_fire_blocked_by_wall() -> None:
    grid = _grid_with_walls((4, 5))
    assert line_of_fire(grid, (2, 5), (6, 5)) is None
    assert line_of_fire(grid, (6, 5), (2, 5)) is None
    assert line_of_fire(grid, (5, 5), (6, 5)) is Orientation.EAST


def test_first_in_line_mirrors_the_engine_ray() -> None:
    players = {"a": (4, 5), "b": (6, 5), "me": (2, 5)}
    assert first_in_line(OPEN, (2, 5), Orientation.EAST, players) == ("a", 2)
    assert first_in_line(OPEN, (2, 5), Orientation.WEST, players) is None
    assert first_in_line(_grid_with_walls((3, 5)), (2, 5), Orientation.EAST, players) is None
    assert first_in_line(OPEN, (2, 5), Orientation.EAST, {"far": (9, 5)}) is None  # 7 tiles away


def test_can_shoot_checks_players_in_between() -> None:
    players = {"friend": (4, 5), "enemy": (6, 5)}
    assert can_shoot(OPEN, (2, 5), "enemy", players) is None
    assert can_shoot(OPEN, (2, 5), "friend", players) is Orientation.EAST
    assert can_shoot(OPEN, (2, 5), "ghost", players) is None


def test_nearest_and_threats() -> None:
    enemies = {"far": _player(9, 9), "near": _player(3, 2), "walled": _player(1, 5), "empty": _player(1, 0, ammo=0)}
    assert nearest((1, 1), enemies) == "empty"
    assert nearest((1, 1), {}) is None
    grid = _grid_with_walls((1, 3))
    assert threats(grid, (1, 1), enemies) == []  # "walled" is behind (1, 3), "empty" has no ammo
    assert threats(OPEN, (1, 1), enemies) == ["walled"]


def test_flee_tile_leaves_the_line_of_fire_and_moves_away() -> None:
    me = _player(5, 5, life=30)
    enemy = {"e": _player(1, 5, dir=0)}
    tile = flee_tile(OPEN, me, enemy)
    assert line_of_fire(OPEN, (1, 5), tile) is None
    assert abs(tile[0] - 1) + abs(tile[1] - 5) > 4


def test_flee_tile_prefers_cover_behind_walls() -> None:
    # A wall column at x=3 except one gap; the bot can hide behind the wall.
    grid = _grid_with_walls(*((3, y) for y in range(10) if y != 9))
    me = _player(4, 2, life=30)
    tile = flee_tile(grid, me, {"e": _player(1, 2)})
    assert line_of_fire(grid, (1, 2), tile) is None


def test_dodge_tile_is_perpendicular() -> None:
    assert dodge_tile(OPEN, (5, 5), (1, 5), {"e": _player(1, 5)}) in {(5, 4), (5, 6)}
    assert dodge_tile(OPEN, (5, 5), (5, 1), {"e": _player(5, 1)}) in {(4, 5), (6, 5)}
    walls = _grid_with_walls((5, 4), (5, 6))
    assert dodge_tile(walls, (5, 5), (1, 5), {"e": _player(1, 5)}) is None
    assert dodge_tile(OPEN, (5, 5), (2, 2), {}) is None


# --- Decision step -------------------------------------------------------------------------------------------------


def test_plan_attacks_an_aligned_enemy_with_a_clear_line() -> None:
    plan = choose_plan(_player(2, 5), {"e": _player(5, 5)}, (), heuristic_decision, OPEN)
    assert plan.state is CombatState.PURSUIT and plan.target == "e"


def test_plan_never_targets_friends() -> None:
    assert choose_plan(_player(2, 5), {"f": _player(5, 5)}, {"f"}, heuristic_decision, OPEN).state is None


def test_plan_flees_when_weak() -> None:
    plan = choose_plan(_player(2, 5, life=20), {"e": _player(5, 5)}, (), heuristic_decision, OPEN)
    assert plan.state is CombatState.FLEE and plan.target == "e"


def test_plan_dodges_an_aligned_winner() -> None:
    def decider(me: Mapping[str, Any], enemy: Mapping[str, Any]) -> Decision:
        return Decision.FLEE

    far = _player(2, 0, life=40, ammo=40)  # aligned, low fear
    plan = choose_plan(_player(2, 6, life=90), {"e": far}, (), decider, OPEN)
    assert plan.state is CombatState.DODGE and plan.target == "e"
    # Behind a wall the same enemy cannot shoot us: nothing to dodge.
    walled = _grid_with_walls((2, 3))
    assert choose_plan(_player(2, 6, life=90), {"e": far}, (), decider, walled).state is None


def test_plan_hunts_opportunities_and_keeps_its_target() -> None:
    visible = {"a": _player(5, 8, life=20, ammo=10), "b": _player(8, 5, life=20, ammo=10)}
    plan = choose_plan(_player(2, 2), visible, (), heuristic_decision, OPEN)
    assert plan.state is CombatState.PURSUIT
    plan_b = choose_plan(_player(2, 2), visible, (), heuristic_decision, OPEN, current_target="b")
    assert plan_b.target == "b"


def test_transition_whitelists() -> None:
    machine = build_state_machine()
    assert isinstance(machine.actual_state, PatrolState)
    machine.set_actual_state(PursuitState)
    with pytest.raises(InvalidTransitionError):
        machine.set_actual_state(PatrolState)  # a lost target goes through SEARCH
    machine.set_actual_state(SearchState)
    machine.set_actual_state(PatrolState)


# --- The real states against the real engine -----------------------------------------------------------------------


class ArenaFighter:
    """Fake agent implementing the ``Fighter`` protocol directly on top of :class:`arena.engine.Arena`."""

    def __init__(
        self,
        arena: Arena,
        name: str,
        *,
        friends: Iterable[str] = (),
        assist: str | None = None,
        decider: Callable[[Mapping[str, Any], Mapping[str, Any]], Decision] = heuristic_decision,
        seed: int = 0,
    ) -> None:
        self.arena = arena
        self._name = name
        arena.add_player(name)
        self.friends = frozenset(friends)
        self.waypoints: list[tuple[int, int]] = []
        self.assist = assist
        self.target: str | None = None
        self.last_seen: tuple[int, int] | None = None
        self.fire_range = arena.config.fire_range
        self.rng = random.Random(seed)
        self._decider = decider
        self._pending: dict[str, Any] = {}
        self.sync()
        self.machine = build_state_machine()
        self.machine.set_context(self)

    @property
    def name(self) -> str:
        return self._name

    def decide(self, me: Mapping[str, Any], enemy: Mapping[str, Any]) -> Decision:
        return self._decider(me, enemy)

    def moveTowards(self, x: int, y: int) -> None:
        self._pending.update(x=x, y=y)

    def lookAt(self, dir: int) -> None:
        self._pending["dir"] = dir

    def fire(self, enable: bool = True) -> None:
        self._pending["fire"] = enable

    def setColor(self, r: int, g: int, b: int) -> None:
        self._pending["led"] = [r, g, b]

    def sync(self) -> None:
        state = self.arena.player_state(self._name)
        for key in ("x", "y", "dir", "life", "ammo", "range"):
            setattr(self, key, state[key])
        self.distance = state["d"]
        self.map = [list(row) for row in self.arena.grid]

    def act(self) -> None:
        if self.life > 0:
            step(self.machine, self)
        self.arena.handle_request(self._name, self._pending)
        self._pending = {}


def _run(
    arena: Arena,
    fighters: Iterable[ArenaFighter],
    ticks: int,
    dummies: Iterable[DummyBot] = (),
    until: Callable[[], bool] | None = None,
    each: Callable[[], None] | None = None,
) -> int:
    fighters, dummies = list(fighters), list(dummies)
    for tick in range(1, ticks + 1):
        for f in fighters:
            f.act()
        for d in dummies:
            arena.handle_request(d.player_id, d.decide(arena))
        arena.tick()
        for f in fighters:
            f.sync()
        if each is not None:
            each()
        if until is not None and until():
            return tick
    return ticks


def _arena(**overrides: Any) -> Arena:
    config = {"mode": Mode.COMBAT, "columns": 10, "rows": 10, "seed": 3, **overrides}
    return Arena(ArenaConfig(**config))


def test_bot_kills_a_stationary_enemy_on_an_open_map() -> None:
    arena = _arena()
    bot = ArenaFighter(arena, "bot")
    arena.add_player("target")
    arena.place_player("bot", 1, 1)
    arena.place_player("target", 7, 6)
    bot.sync()
    ticks = _run(arena, [bot], 150, until=lambda: arena.player_state("target")["life"] <= 0)
    assert arena.player_state("target")["life"] <= 0, f"target alive after {ticks} ticks"
    final = arena.player_state("bot")
    assert final["nKill"] == 1
    assert final["nFire"] <= 15  # no ammo wasted while not aligned


def test_bot_flees_from_a_stronger_aligned_enemy() -> None:
    arena = _arena()
    bot = ArenaFighter(arena, "bot")
    arena.add_player("dummy-1")
    arena.place_player("bot", 7, 5)
    arena.place_player("dummy-1", 2, 5)  # faces east (dir 0): bot in its line of fire, 5 tiles away
    arena._players["bot"].life = 30  # test-only: make the bot the weaker one
    bot.sync()
    dummy = DummyBot("dummy-1", seed=1, move_chance=0.0, aggressive=True)
    states: list[type] = []
    _run(arena, [bot], 25, dummies=[dummy], each=lambda: states.append(type(bot.machine.actual_state)))
    final = arena.player_state("bot")
    assert final["life"] == 30  # it left the line of fire before the first shot landed
    assert states[0] is FleeState
    me, enemy = (final["x"], final["y"]), (2, 5)
    assert line_of_fire(arena.grid, enemy, me) is None or abs(me[0] - 2) + abs(me[1] - 5) > 5


def test_bot_does_not_shoot_through_walls() -> None:
    arena = _arena()
    bot = ArenaFighter(arena, "bot")
    arena.add_player("target")
    arena.place_player("bot", 1, 5)
    arena.place_player("target", 5, 5)
    for wall in ((4, 5), (6, 5), (5, 4), (5, 6)):  # target walled in: never in any line of fire
        arena.set_wall(*wall)
    bot.sync()
    _run(arena, [bot], 60)
    assert arena.player_state("target")["life"] == 100
    assert arena.player_state("bot")["nFire"] == 0


def test_bot_does_not_shoot_friends() -> None:
    arena = _arena()
    bot = ArenaFighter(arena, "bot", friends={"friend"})
    arena.add_player("friend")
    arena.place_player("bot", 1, 5)
    arena.place_player("friend", 4, 5)
    bot.sync()
    bot.lookAt(int(Orientation.EAST))  # facing the friend from the start
    _run(arena, [bot], 60)
    assert arena.player_state("friend")["life"] == 100
    assert arena.player_state("bot")["nHit"] == 0


def test_bot_does_not_shoot_an_enemy_behind_a_friend() -> None:
    arena = _arena()
    bot = ArenaFighter(arena, "bot", friends={"friend"})
    for name in ("friend", "enemy"):
        arena.add_player(name)
    arena.place_player("bot", 1, 5)
    arena.place_player("friend", 3, 5)
    arena.place_player("enemy", 5, 5)
    bot.sync()
    _run(arena, [bot], 80, until=lambda: arena.player_state("enemy")["life"] <= 0)
    assert arena.player_state("friend")["life"] == 100
    assert arena.player_state("enemy")["life"] <= 0  # it went around the friend


def test_pursuit_goes_through_search_when_the_target_disappears() -> None:
    arena = _arena()
    bot = ArenaFighter(arena, "bot")
    arena.add_player("target")
    arena.place_player("bot", 1, 1)
    arena.place_player("target", 4, 8)
    bot.sync()
    _run(arena, [bot], 3)
    assert isinstance(bot.machine.actual_state, PursuitState)
    arena.remove_player("target")
    _run(arena, [bot], 2 + 10)
    history = bot.machine.history
    assert SearchState in history
    assert history.index(SearchState) > history.index(PursuitState)
    assert isinstance(bot.machine.actual_state, PatrolState)


def test_assist_follows_a_friend() -> None:
    arena = _arena()
    bot = ArenaFighter(arena, "bot", friends={"buddy"}, assist="buddy")
    arena.add_player("buddy")
    arena.place_player("bot", 0, 0)
    arena.place_player("buddy", 6, 6)
    bot.sync()
    _run(arena, [bot], 20)
    assert abs(bot.x - 6) + abs(bot.y - 6) <= 2
    assert arena.player_state("buddy")["life"] == 100


def test_dodge_state_steps_off_the_line() -> None:
    arena = _arena()

    def scared(me: Mapping[str, Any], enemy: Mapping[str, Any]) -> Decision:
        return Decision.FLEE

    bot = ArenaFighter(arena, "bot", decider=scared)
    arena.add_player("shooter")
    arena.place_player("bot", 5, 7)
    arena.place_player("shooter", 5, 2)  # aligned, 5 tiles away, weak: low fear, so DODGE rather than FLEE
    arena._players["shooter"].ammo = 30  # test-only
    arena._players["shooter"].life = 30
    bot.sync()
    apply_plan(bot.machine, bot)
    assert isinstance(bot.machine.actual_state, DodgeState)
    _run(arena, [bot], 1)
    assert bot.x != 5 and bot.y == 7  # one perpendicular step, no turning tick lost
