"""Combat behaviours: pure tactical helpers, the decision step and the states of the combat bot.

Layout:

- **Pure helpers** (no agent, no network): line of fire, first player hit by a shot, threats, firing spots,
  flee and dodge tiles. They follow the arena rules (``docs/CONTRACTS.md``, section 5): a shot is a straight ray in
  ``dir`` of at most ``fire_range`` tiles, stopped by walls, that hits the first player on its way.
- :class:`Fighter`: the small :class:`typing.Protocol` the states need from an agent. The real
  :class:`~src.bot_de_combat.Guard.FighterAgent` implements it on top of pytactx; tests implement it on top of
  :class:`arena.engine.Arena` directly.
- :func:`choose_plan` / :func:`apply_plan`: the single place where the state is chosen, every update, from the
  decisions (:class:`~src.bot_de_combat.training.Decision`) taken about every visible enemy.
- The states (``PATROL``, ``PURSUIT``, ``FLEE``, ``DODGE``, ``SEARCH``, ``ASSIST``), registered in
  :class:`CombatState`, with ``transitions`` whitelists and an ``on_enter`` hook that sets the LED colour.

A tick of the arena applies the requests (``dir`` first, so a ``dir`` sent with a move avoids the turning tick),
then moves every player one tile, then fires. The states therefore send ``lookAt(move direction)`` with every step,
and check a shot from the tile the bot will stand on.
"""

from __future__ import annotations

import logging
import random
from collections import deque
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from typing import Any, ClassVar, NamedTuple, Protocol

from src.bot_de_combat.training import FIRE_RANGE, FLEE_FEAR, LOW_LIFE, Decision, fear_factor
from src.utils.algo.Dijkstra import PathFinder
from src.utils.pytactx.orientation import Orientation
from src.utils.state_machine import AbcState, BaseStateEnum, EasyStateMachine, StateMachine

_log = logging.getLogger(__name__)

Coord = tuple[int, int]
Grid = Sequence[Sequence[int]]
Decider = Callable[[Mapping[str, Any], Mapping[str, Any]], Decision]
"""``(me, enemy) -> Decision``, e.g. :func:`~src.bot_de_combat.training.heuristic_decision`."""

FLEE_RADIUS: int = 8
"""Maximum path length (tiles) of the flee destinations considered."""
LINE_PENALTY: float = 1.0
"""Flee score added for every enemy with a clear line of fire on a candidate tile."""
STEP_COST: float = 0.002
"""Flee score added per tile of path: a tie-break, so that equally safe tiles closer to us win."""
SEARCH_UPDATES: int = 8
"""Updates spent in SEARCH before going back to PATROL / ASSIST."""
FLEE_CALM_UPDATES: int = 10
"""Updates without any visible enemy before FLEE gives way to the idle state (avoids flapping at view range)."""
ASSIST_DISTANCE: int = 2
"""Manhattan distance kept from the assisted friend."""

COLORS: dict[str, tuple[int, int, int]] = {
    "PATROL": (42, 212, 117),
    "PURSUIT": (0, 0, 255),
    "FLEE": (117, 117, 117),
    "DODGE": (255, 140, 0),
    "SEARCH": (122, 42, 117),
    "ASSIST": (0, 255, 0),
}
"""LED colour per state (cosmetic: friendliness is decided by name, never by colour)."""


# --- Agent protocol ------------------------------------------------------------------------------------------------


class Fighter(Protocol):
    """What the combat states need from an agent (pytactx English API plus a little memory).

    ``range`` maps the names of the *other* visible players to their state (``x, y, dir, life, ammo, ...``);
    ``map`` is the arena grid ``map[y][x]`` (0 free, 1 wall), empty until the arena state arrived;
    ``distance`` is the arena ``d``: tiles to the first player in our line of fire, 0 if none.
    """

    x: int
    y: int
    dir: int
    life: int
    ammo: int
    distance: int
    range: dict[str, Any]
    map: Any
    friends: frozenset[str]
    waypoints: list[Coord]
    assist: str | None
    target: str | None
    last_seen: Coord | None
    fire_range: int
    rng: random.Random

    @property
    def name(self) -> str:
        """Our player id."""
        ...

    def decide(self, me: Mapping[str, Any], enemy: Mapping[str, Any]) -> Decision:
        """Decision about one enemy (trained model or heuristic)."""
        ...

    def moveTowards(self, x: int, y: int) -> None: ...

    def lookAt(self, dir: int) -> None: ...

    def fire(self, enable: bool = True) -> None: ...

    def setColor(self, r: int, g: int, b: int) -> None: ...


# --- Pure helpers --------------------------------------------------------------------------------------------------


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def manhattan(a: Coord, b: Coord) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def position(entity: Mapping[str, Any]) -> Coord:
    """``(x, y)`` of a player state mapping."""
    return int(entity["x"]), int(entity["y"])


def positions(players: Mapping[str, Mapping[str, Any]]) -> dict[str, Coord]:
    """``{name: (x, y)}`` of a ``range``-like mapping."""
    return {name: position(state) for name, state in players.items()}


def is_free(grid: Grid, cell: Coord) -> bool:
    """True if ``cell`` is inside the grid and not a wall."""
    x, y = cell
    return 0 <= y < len(grid) and 0 <= x < len(grid[y]) and grid[y][x] == 0


def aligned(a: Coord, b: Coord) -> bool:
    """True if ``a`` and ``b`` are distinct tiles on the same row or column."""
    return a != b and (a[0] == b[0] or a[1] == b[1])


def direction_to(origin: Coord, target: Coord) -> Orientation:
    """Direction from ``origin`` to an aligned ``target``; ``ValueError`` if they are not aligned."""
    if not aligned(origin, target):
        raise ValueError(f"{origin} and {target} are not on the same row or column")
    return Orientation.from_delta(_sign(target[0] - origin[0]), _sign(target[1] - origin[1]))


def line_of_fire(grid: Grid, shooter: Coord, target: Coord, fire_range: int = FIRE_RANGE) -> Orientation | None:
    """Direction to shoot from ``shooter`` to hit ``target`` as far as walls are concerned, or None.

    The target must be on the same row or column, within ``fire_range`` tiles, with no wall in between.
    Other players are ignored (see :func:`first_in_line`).
    """
    if not aligned(shooter, target) or manhattan(shooter, target) > fire_range:
        return None
    direction = direction_to(shooter, target)
    dx, dy = direction.get_coords_delta()
    for step in range(1, manhattan(shooter, target)):
        if not is_free(grid, (shooter[0] + dx * step, shooter[1] + dy * step)):
            return None
    return direction


def first_in_line(
    grid: Grid, origin: Coord, direction: int, players: Mapping[str, Coord], fire_range: int = FIRE_RANGE
) -> tuple[str, int] | None:
    """``(name, distance)`` of the first player a shot from ``origin`` in ``direction`` would hit, or None.

    Mirrors the arena ray: at most ``fire_range`` tiles, stopped by walls and the border.
    """
    by_tile = {pos: name for name, pos in players.items() if pos != origin}
    dx, dy = Orientation(direction).get_coords_delta()
    x, y = origin
    for dist in range(1, fire_range + 1):
        x, y = x + dx, y + dy
        if not is_free(grid, (x, y)):
            return None
        if (x, y) in by_tile:
            return by_tile[(x, y)], dist
    return None


def can_shoot(
    grid: Grid, shooter: Coord, target: str, players: Mapping[str, Coord], fire_range: int = FIRE_RANGE
) -> Orientation | None:
    """Direction to fire from ``shooter`` so that the first player hit is ``target``, or None."""
    if target not in players:
        return None
    direction = line_of_fire(grid, shooter, players[target], fire_range)
    if direction is None:
        return None
    hit = first_in_line(grid, shooter, direction, players, fire_range)
    return direction if hit is not None and hit[0] == target else None


def nearest(origin: Coord, players: Mapping[str, Mapping[str, Any]]) -> str | None:
    """Name of the player closest to ``origin`` (Euclidean, ties by name), or None if there is none."""
    if not players:
        return None
    return min(players, key=lambda n: ((players[n]["x"] - origin[0]) ** 2 + (players[n]["y"] - origin[1]) ** 2, n))


def enemies_of(players: Mapping[str, Mapping[str, Any]], friends: Collection[str]) -> dict[str, Mapping[str, Any]]:
    """Visible players that are alive and not friends."""
    return {n: s for n, s in players.items() if n not in friends and s.get("life", 1) > 0}


def threats(
    grid: Grid, me: Coord, enemies: Mapping[str, Mapping[str, Any]], fire_range: int = FIRE_RANGE
) -> list[str]:
    """Enemies with ammo that have a clear line of fire (walls only) on ``me``, nearest first."""
    found = [
        n
        for n, e in enemies.items()
        if e.get("ammo", 1) > 0 and line_of_fire(grid, position(e), me, fire_range) is not None
    ]
    return sorted(found, key=lambda n: (manhattan(position(enemies[n]), me), n))


def reachable(grid: Grid, start: Coord, blocked: Collection[Coord] = (), radius: int | None = None) -> dict[Coord, int]:
    """BFS path lengths from ``start`` to every free tile reachable without crossing ``blocked`` tiles."""
    dist = {start: 0}
    queue = deque([start])
    while queue:
        cell = queue.popleft()
        if radius is not None and dist[cell] >= radius:
            continue
        for direction in Orientation:
            dx, dy = direction.get_coords_delta()
            nxt = (cell[0] + dx, cell[1] + dy)
            if nxt not in dist and nxt not in blocked and is_free(grid, nxt):
                dist[nxt] = dist[cell] + 1
                queue.append(nxt)
    return dist


def firing_spots(grid: Grid, target: Coord, fire_range: int = FIRE_RANGE) -> Iterator[Coord]:
    """Tiles from which ``target`` is in the line of fire (walls only): its row and column up to the first wall."""
    for direction in Orientation:
        dx, dy = direction.get_coords_delta()
        for dist in range(1, fire_range + 1):
            cell = (target[0] + dx * dist, target[1] + dy * dist)
            if not is_free(grid, cell):
                break
            yield cell


def flee_tile(
    grid: Grid,
    me: Mapping[str, Any],
    enemies: Mapping[str, Mapping[str, Any]],
    *,
    occupied: Collection[Coord] = (),
    radius: int = FLEE_RADIUS,
    fire_range: int = FIRE_RANGE,
) -> Coord:
    """Safest tile reachable within ``radius`` steps (our own tile if nothing is better).

    Score (lower is better) = sum of the fear factors of ``enemies`` if we stood there
    + :data:`LINE_PENALTY` per enemy with ammo and a clear line of fire on the tile + :data:`STEP_COST` per step.
    The fear factor already grows when enemies are close, so this maximises the distance to the threats while
    preferring tiles out of their rows and columns.
    """
    origin = position(me)
    best: tuple[float, int, Coord] | None = None
    for cell, steps in reachable(grid, origin, set(occupied) - {origin}, radius).items():
        here = {**me, "x": cell[0], "y": cell[1]}
        score = sum(fear_factor(here, e) for e in enemies.values())
        score += LINE_PENALTY * sum(
            1 for e in enemies.values() if e.get("ammo", 1) > 0 and line_of_fire(grid, position(e), cell, fire_range)
        )
        score += STEP_COST * steps
        key = (score, steps, cell)
        if best is None or key < best:
            best = key
    return best[2] if best is not None else origin


def dodge_tile(
    grid: Grid,
    me: Coord,
    shooter: Coord,
    enemies: Mapping[str, Mapping[str, Any]],
    *,
    occupied: Collection[Coord] = (),
    fire_range: int = FIRE_RANGE,
) -> Coord | None:
    """Neighbour tile that leaves ``shooter``'s row/column (fewest enemy lines of fire on it), or None.

    Only perpendicular steps are considered: stepping along the line keeps us in the line of fire.
    """
    if me[1] == shooter[1]:
        candidates = [(me[0], me[1] - 1), (me[0], me[1] + 1)]
    elif me[0] == shooter[0]:
        candidates = [(me[0] - 1, me[1]), (me[0] + 1, me[1])]
    else:
        return None
    free = [c for c in candidates if is_free(grid, c) and c not in occupied]
    if not free:
        return None

    def exposure(cell: Coord) -> tuple[int, float, Coord]:
        lines = sum(1 for e in enemies.values() if line_of_fire(grid, position(e), cell, fire_range))
        closest = min((manhattan(position(e), cell) for e in enemies.values()), default=0)
        return lines, -closest, cell

    return min(free, key=exposure)


# --- Decision step -------------------------------------------------------------------------------------------------


class Plan(NamedTuple):
    """Result of :func:`choose_plan`: the combat state wanted (None = no combat need) and its target."""

    state: CombatState | None
    target: str | None = None


def _pick(candidates: Sequence[str], enemies: Mapping[str, Mapping[str, Any]], me: Coord, current: str | None) -> str:
    """Keep the current target if it is still a candidate (no flapping), else the nearest, weakest one."""
    if current in candidates:
        return current
    return min(candidates, key=lambda n: (manhattan(position(enemies[n]), me), enemies[n].get("life", 0), n))


def choose_plan(
    me: Mapping[str, Any],
    visible: Mapping[str, Mapping[str, Any]],
    friends: Collection[str],
    decider: Decider,
    grid: Grid,
    *,
    fire_range: int = FIRE_RANGE,
    current_target: str | None = None,
) -> Plan:
    """Pick the combat state from the decisions about every visible enemy (first rule that matches):

    1. some enemy says ``FLEE`` and (our life <= ``LOW_LIFE`` or its fear factor >= ``FLEE_FEAR``) → ``FLEE``
       (target: the most frightening one);
    2. some enemy says ``FLEE`` (aligned enemy that wins the shoot-out) and has a clear line of fire on us
       → ``DODGE`` (target: the nearest such shooter);
    3. some enemy says ``ATTACK`` and we can hit it now (walls and players in between checked) → ``PURSUIT``;
    4. some enemy says ``ATTACK`` or ``OPPORTUNITY`` → ``PURSUIT`` (move to a firing spot first);
    5. otherwise no combat need (``Plan(None)``): :func:`apply_plan` keeps or picks a peaceful state.

    Friends are never targets. The decisions ignore walls, so rules 2 and 3 re-check the line of fire.
    """
    my_pos = position(me)
    enemies = enemies_of(visible, friends)
    if not enemies:
        return Plan(None)
    decisions = {n: decider(me, e) for n, e in enemies.items()}
    fleeing = [n for n, d in decisions.items() if d is Decision.FLEE]
    if fleeing:
        fears = {n: fear_factor(me, enemies[n]) for n in fleeing}
        scariest = max(fleeing, key=lambda n: (fears[n], n))
        if me.get("life", 100) <= LOW_LIFE or fears[scariest] >= FLEE_FEAR:
            return Plan(CombatState.FLEE, scariest)
        shooters = [n for n in threats(grid, my_pos, enemies, fire_range) if n in fleeing]
        if shooters:
            return Plan(CombatState.DODGE, shooters[0])
    players = positions(visible)
    hunt = [n for n, d in decisions.items() if d in (Decision.ATTACK, Decision.OPPORTUNITY)]
    ready = [n for n in hunt if decisions[n] is Decision.ATTACK and can_shoot(grid, my_pos, n, players, fire_range)]
    if ready:
        return Plan(CombatState.PURSUIT, _pick(ready, enemies, my_pos, current_target))
    if hunt:
        return Plan(CombatState.PURSUIT, _pick(hunt, enemies, my_pos, current_target))
    return Plan(None)


def me_state(agent: Fighter) -> dict[str, Any]:
    """Our own state as the mapping expected by the decision functions."""
    return {"x": agent.x, "y": agent.y, "dir": agent.dir, "life": agent.life, "ammo": agent.ammo}


def idle_state(agent: Fighter) -> CombatState:
    """Peaceful state: ``ASSIST`` when a friend to follow is configured, else ``PATROL``."""
    return CombatState.ASSIST if agent.assist else CombatState.PATROL


def apply_plan(machine: StateMachine, agent: Fighter) -> Plan:
    """Choose the state for this update and switch to it (the only place where combat transitions are decided).

    Without combat need: PURSUIT goes to SEARCH (the target was lost), SEARCH finishes on its own, FLEE stays until
    it is calm (:data:`FLEE_CALM_UPDATES`), the others go to the idle state. Does nothing until the arena map is known.
    """
    if not agent.map:
        return Plan(None)
    current = type(machine.actual_state)
    plan = choose_plan(
        me_state(agent), agent.range, agent.friends, agent.decide, agent.map,
        fire_range=agent.fire_range, current_target=agent.target,
    )
    if plan.state is not None:
        agent.target = plan.target
        wanted: type[AbcState] = plan.state.value
    elif current is PursuitState:
        wanted = SearchState
    elif current is SearchState or (current is FleeState and not machine.get_state(FleeState).calm):
        wanted = current  # SEARCH ends on its own; FLEE waits a little before coming back into view
    else:
        wanted = idle_state(agent).value
    if wanted is not current:
        _log.info("%s: %s -> %s (target %s)", agent.name, current.__name__, wanted.__name__, plan.target)
        machine.set_actual_state(wanted)
    return plan


def step(machine: StateMachine, agent: Fighter) -> None:
    """One full update without pytactx: :func:`apply_plan`, then the current state's ``handle``."""
    apply_plan(machine, agent)
    machine.handle()


# --- Actions shared by the states ----------------------------------------------------------------------------------


def _occupied(agent: Fighter) -> set[Coord]:
    return set(positions(agent.range).values())


def move_step(agent: Fighter, goal: Coord, occupied: Collection[Coord]) -> tuple[Coord, Orientation] | None:
    """Send one A* step towards ``goal`` (facing the move, so no turning tick is lost).

    :return: ``(next tile, direction)`` or None if we are on ``goal`` or it is unreachable.
    """
    me = (agent.x, agent.y)
    if me == goal or not is_free(agent.map, goal):
        return None
    path = PathFinder(agent.map).find_path(me, goal, extra_blocked=occupied)
    if path is None or len(path) < 2:
        return None
    nxt = path[1]
    direction = direction_to(me, nxt)
    agent.lookAt(int(direction))
    agent.moveTowards(*nxt)
    return nxt, direction


def fire_if_enemy_ahead(agent: Fighter, origin: Coord, direction: int) -> bool:
    """Fire (or cease fire) depending on whether the first player hit from ``origin`` in ``direction`` is an enemy.

    ``origin`` / ``direction`` are where the bot will stand and face when the shot happens (after this tick's move).
    """
    players = positions(agent.range)
    hit = first_in_line(agent.map, origin, direction, players, agent.fire_range)
    enemy = hit is not None and hit[0] not in agent.friends and agent.ammo > 0
    agent.fire(enemy)
    return enemy


def _act_and_fire(agent: Fighter, moved: tuple[Coord, Orientation] | None) -> None:
    if moved is None:
        fire_if_enemy_ahead(agent, (agent.x, agent.y), agent.dir)
    else:
        fire_if_enemy_ahead(agent, moved[0], int(moved[1]))


# --- States --------------------------------------------------------------------------------------------------------


class CombatBaseState(AbcState):
    """Base of the combat states: sets the LED colour of the state on entry."""

    label: ClassVar[str] = ""

    def on_enter(self, agent: Fighter) -> None:
        agent.setColor(*COLORS[self.label])
        self._log.debug("%s enters %s", agent.name, self.label)


class _Wanderer(CombatBaseState):
    """Walks through ``agent.waypoints`` in a loop, or to random reachable tiles when there are none."""

    def __init__(self, machine: StateMachine | None = None) -> None:
        super().__init__(machine)
        self._goal: Coord | None = None
        self._index = 0

    def on_enter(self, agent: Fighter) -> None:
        super().on_enter(agent)
        self._goal = None

    def _next_goal(self, agent: Fighter, occupied: Collection[Coord]) -> Coord | None:
        me = (agent.x, agent.y)
        valid = [w for w in agent.waypoints if is_free(agent.map, w)]
        if valid:
            self._index %= len(valid)
            goal = valid[self._index]
            self._index += 1
            return goal
        tiles = sorted(c for c, d in reachable(agent.map, me, occupied).items() if d >= 3)
        return agent.rng.choice(tiles) if tiles else None

    def wander(self, agent: Fighter) -> None:
        occupied = _occupied(agent)
        if self._goal is None or self._goal == (agent.x, agent.y):
            self._goal = self._next_goal(agent, occupied)
        moved = move_step(agent, self._goal, occupied) if self._goal is not None else None
        if moved is None and self._goal is not None and self._goal != (agent.x, agent.y):
            self._goal = None  # unreachable (a player in the way...): pick another one next update
        _act_and_fire(agent, moved)


class PatrolState(_Wanderer):
    """Walk the waypoints (or random tiles) with A*, shooting enemies that happen to be in front."""

    label = "PATROL"

    def handle(self, agent: Fighter) -> None:
        self.wander(agent)


class PursuitState(CombatBaseState):
    """Reach a tile aligned with ``agent.target`` within fire range (A*), face it and fire when the line is clear."""

    label = "PURSUIT"

    def handle(self, agent: Fighter) -> None:
        me = (agent.x, agent.y)
        enemy = agent.range.get(agent.target) if agent.target else None
        occupied = _occupied(agent)
        if enemy is None:  # lost from view: go to where it was; apply_plan switches to SEARCH next update
            agent.fire(False)
            if agent.last_seen is not None:
                move_step(agent, agent.last_seen, occupied)
            return
        target_pos = position(enemy)
        agent.last_seen = target_pos
        players = positions(agent.range)
        direction = can_shoot(agent.map, me, agent.target, players, agent.fire_range)
        if direction is not None and agent.ammo > 0:
            if agent.dir == direction:
                # Already facing it: confirm with the arena sensor (d = distance to the first player in line).
                agent.fire(agent.distance == manhattan(me, target_pos))
            else:
                agent.lookAt(int(direction))  # a dir request does not use the tick: the shot goes this way
                agent.fire(True)
            return
        agent.fire(False)
        goal = self._firing_spot(agent, target_pos, players, occupied)
        if goal is not None:
            move_step(agent, goal, occupied)

    def _firing_spot(
        self, agent: Fighter, target_pos: Coord, players: Mapping[str, Coord], occupied: Collection[Coord]
    ) -> Coord | None:
        me = (agent.x, agent.y)
        dist = reachable(agent.map, me, occupied)
        others = {n: p for n, p in players.items() if n != agent.target}
        spots = [
            s
            for s in firing_spots(agent.map, target_pos, agent.fire_range)
            if s in dist and s not in occupied
            and first_in_line(agent.map, s, direction_to(s, target_pos), others, agent.fire_range) is None
        ]
        if spots:
            return min(spots, key=lambda s: (dist[s], -manhattan(s, target_pos), s))
        # No firing spot reachable (target walled in...): get as close as possible.
        closest = min(dist, key=lambda c: (manhattan(c, target_pos), dist[c], c))
        return None if closest == me else closest


class FleeState(CombatBaseState):
    """Go to the reachable tile that minimises the enemies' fear factors and lines of fire (A*)."""

    label = "FLEE"

    def __init__(self, machine: StateMachine | None = None) -> None:
        super().__init__(machine)
        self._quiet = 0

    def on_enter(self, agent: Fighter) -> None:
        super().on_enter(agent)
        self._quiet = 0

    @property
    def calm(self) -> bool:
        """True once no enemy was seen for :data:`FLEE_CALM_UPDATES` updates (then the bot may leave FLEE)."""
        return self._quiet >= FLEE_CALM_UPDATES

    def handle(self, agent: Fighter) -> None:
        enemies = enemies_of(agent.range, agent.friends)
        occupied = _occupied(agent)
        moved = None
        self._quiet = 0 if enemies else self._quiet + 1
        if enemies:
            me = (agent.x, agent.y)
            shooters = threats(agent.map, me, enemies, agent.fire_range)
            side = (
                dodge_tile(agent.map, me, position(enemies[shooters[0]]), enemies,
                           occupied=occupied, fire_range=agent.fire_range)
                if shooters else None
            )
            if side is not None:  # in a line of fire: leave it first, running along it means being shot
                moved = move_step(agent, side, occupied)
            else:
                goal = flee_tile(agent.map, me_state(agent), enemies, occupied=occupied, fire_range=agent.fire_range)
                moved = move_step(agent, goal, occupied)
        _act_and_fire(agent, moved)


class DodgeState(CombatBaseState):
    """Step off the row/column of ``agent.target`` (an aligned enemy that can shoot us)."""

    label = "DODGE"

    def handle(self, agent: Fighter) -> None:
        enemies = enemies_of(agent.range, agent.friends)
        shooter = enemies.get(agent.target) if agent.target else None
        occupied = _occupied(agent)
        moved = None
        if shooter is not None:
            tile = dodge_tile(
                agent.map, (agent.x, agent.y), position(shooter), enemies,
                occupied=occupied, fire_range=agent.fire_range,
            )
            if tile is not None:
                moved = move_step(agent, tile, occupied)
            else:  # cornered: get away along the safest path
                goal = flee_tile(agent.map, me_state(agent), enemies, occupied=occupied, fire_range=agent.fire_range)
                moved = move_step(agent, goal, occupied)
        _act_and_fire(agent, moved)


class SearchState(CombatBaseState):
    """Go to where the target was last seen, look around for a few updates, then go back to the idle state."""

    label = "SEARCH"

    def __init__(self, machine: StateMachine | None = None) -> None:
        super().__init__(machine)
        self._left = SEARCH_UPDATES

    def on_enter(self, agent: Fighter) -> None:
        super().on_enter(agent)
        self._left = SEARCH_UPDATES

    def handle(self, agent: Fighter) -> None:
        self._left -= 1
        if self._left < 0:
            agent.last_seen = None
            agent.target = None
            self.switch_state(idle_state(agent))
            return
        occupied = _occupied(agent)
        moved = None
        if agent.last_seen is not None and agent.last_seen != (agent.x, agent.y):
            moved = move_step(agent, agent.last_seen, occupied)
            if moved is None:
                agent.last_seen = None
        if moved is None:  # scan: turn a quarter each update
            agent.lookAt((agent.dir + 1) % 4)
            fire_if_enemy_ahead(agent, (agent.x, agent.y), (agent.dir + 1) % 4)
        else:
            _act_and_fire(agent, moved)


class AssistState(_Wanderer):
    """Stay within :data:`ASSIST_DISTANCE` tiles of the friend ``agent.assist``; wander while it is not visible."""

    label = "ASSIST"

    def handle(self, agent: Fighter) -> None:
        friend = agent.range.get(agent.assist) if agent.assist else None
        if friend is None:
            self.wander(agent)
            return
        me = (agent.x, agent.y)
        friend_pos = position(friend)
        moved = None
        if manhattan(me, friend_pos) > ASSIST_DISTANCE:
            occupied = _occupied(agent)
            dist = reachable(agent.map, me, occupied)
            near = [c for c in dist if manhattan(c, friend_pos) <= ASSIST_DISTANCE]
            if near:
                goal = min(near, key=lambda c: (dist[c], c))
                moved = move_step(agent, goal, occupied)
        _act_and_fire(agent, moved)


class CombatState(BaseStateEnum):
    """Registry of the combat states."""

    PATROL = PatrolState
    PURSUIT = PursuitState
    FLEE = FleeState
    DODGE = DodgeState
    SEARCH = SearchState
    ASSIST = AssistState


PatrolState.transitions = frozenset({PursuitState, FleeState, DodgeState, AssistState})
AssistState.transitions = frozenset({PursuitState, FleeState, DodgeState, PatrolState})
PursuitState.transitions = frozenset({FleeState, DodgeState, SearchState})  # a lost target is always searched
FleeState.transitions = frozenset({DodgeState, PursuitState, PatrolState, AssistState})
DodgeState.transitions = frozenset({FleeState, PursuitState, PatrolState, AssistState})
SearchState.transitions = frozenset({PursuitState, FleeState, DodgeState, PatrolState, AssistState})


def build_state_machine(initial: CombatState = CombatState.PATROL) -> StateMachine:
    """A state machine with every combat state registered, starting in ``initial``."""
    return EasyStateMachine(initial, list(CombatState))
