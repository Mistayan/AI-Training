"""States of the race bot, and the grid navigation they use.

The states only rely on :class:`RunnerContext` (a small protocol), so they can be driven by the real
:class:`~src.bot_de_course.runner_agent.RunnerAgent` (pytactx over MQTT) or by a fake agent in tests.

Flow (one ``handle`` per agent update)::

    ORIENTATE --> DELIVER --> ORIENTATE ...      (one straight leg per DELIVER)
        |  \\                     \\
        |   +--> UNSTUCK -------> ORIENTATE      (standing on a target that is not checked yet, e.g. START)
        +------> FINISHED                         (race finished: ``rank > 0``, the agent is stopped)

Arena movement rules (docs/CONTRACTS.md, section 5): one tile per tick towards the destination, along the
axis with the larger remaining delta; a tick is spent turning when the move direction differs from ``dir``,
but a ``dir`` request turns *without* using the tick. So the bot sends straight legs only, and
:attr:`TurnMode.COMBINED` sends the turn together with the move: turning never costs a tick.
"""

from __future__ import annotations

import heapq
import itertools
import logging
from collections.abc import Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, NamedTuple, Protocol, runtime_checkable

from src.utils.algo.Dijkstra import Coord, NoPathError, PathFinder
from src.utils.algo.ISolver import City
from src.utils.pytactx.orientation import Orientation
from src.utils.state_machine import AbcState, BaseStateEnum, EasyStateMachine, StateRef

if TYPE_CHECKING:
    from src.utils.state_machine import StateMachine

__all__ = [
    "STILL_LIMIT",
    "DeliverState",
    "FinishedState",
    "Leg",
    "Navigator",
    "OrientateState",
    "RunnerContext",
    "RunnerStateEnum",
    "TurnMode",
    "UnstuckState",
    "build_state_machine",
]

_log = logging.getLogger(__name__)

#: Updates without moving (while a move is requested) before the path is planned again.
STILL_LIMIT = 5


class TurnMode(StrEnum):
    """How the bot handles a change of direction between two legs."""

    NONE = "none"
    """Only send the destination; the arena spends one tick turning."""
    SEPARATE = "separate"
    """Send ``dir`` alone, wait until the agent faces the leg, then send the destination."""
    COMBINED = "combined"
    """Send ``dir`` and the destination in the same request: the turn is free (default, fastest)."""


class Leg(NamedTuple):
    """A straight part of a path."""

    end: Coord
    direction: Orientation
    length: int


# ---------------------------------------------------------------------------------------------- navigation
class Navigator:
    """Shortest paths on the arena grid, with walls learnt from collisions.

    Among the shortest paths, :meth:`plan` returns one with the fewest turns, which means fewer legs,
    fewer requests, and fewer ticks when turns are not free.
    """

    def __init__(self, grid: Sequence[Sequence[int]]) -> None:
        """
        :param grid: ``grid[y][x]``, ``0`` free, ``1`` wall. Copied.
        :raises ValueError: if the grid is empty or not rectangular.
        """
        if not grid or not grid[0]:
            raise ValueError("the grid must not be empty")
        self._known_walls: set[Coord] = set()
        self._grid: list[list[int]] = [list(row) for row in grid]
        self._finder = PathFinder(self._grid)
        self.leg: Leg | None = None
        """The leg being walked (set by ORIENTATE, read by DELIVER)."""

    @classmethod
    def open_grid(cls, columns: int, rows: int) -> Navigator:
        """A navigator for an unknown map: every tile is free until a collision says otherwise."""
        return cls([[0] * columns for _ in range(rows)])

    @property
    def finder(self) -> PathFinder:
        return self._finder

    def is_free(self, cell: Coord) -> bool:
        return self._finder.in_bounds(cell) and not self._finder.is_blocked(cell)

    def sync(self, grid: Sequence[Sequence[int]] | None) -> None:
        """Take a newer map from the arena (same size), keeping the walls learnt from collisions."""
        if not grid or len(grid) != len(self._grid) or len(grid[0]) != len(self._grid[0]):
            return
        self._grid = [list(row) for row in grid]
        for x, y in self._known_walls:
            self._grid[y][x] = 1
        self._finder = PathFinder(self._grid)

    def block(self, cell: Coord) -> None:
        """Mark ``cell`` as a wall (e.g. the tile we just collided with). Ignored outside the grid."""
        if self._finder.in_bounds(cell):
            _log.info("wall learnt at %s", cell)
            self._known_walls.add(cell)
            self._grid[cell[1]][cell[0]] = 1

    def plan(self, start: Coord, goal: Coord, facing: int | None = None) -> list[Coord]:
        """Shortest path ``[start, ..., goal]`` with the fewest turns.

        A BFS from ``goal`` gives the exact remaining distance of every tile; only moves that bring it down by
        one are kept (so the path is a shortest one, like A*), and a Dijkstra over ``(tile, direction)`` picks
        the path with the fewest direction changes, counting the first turn from ``facing``.

        :raises NoPathError: if ``goal`` cannot be reached from ``start``.
        :raises ValueError: if ``start`` or ``goal`` is outside the grid.
        """
        if start == goal:
            return [start]
        if not self._finder.in_bounds(start):
            raise ValueError(f"start {start} is outside the grid")
        remaining = self._finder.distance_map(goal) if self.is_free(goal) else {}
        if start not in remaining:
            raise NoPathError(f"no path from {start} to {goal}")
        tie = itertools.count()
        best: dict[tuple[Coord, int | None], int] = {(start, facing): 0}
        parent: dict[tuple[Coord, int | None], tuple[Coord, int | None]] = {}
        heap: list[tuple[int, int, Coord, int | None]] = [(0, next(tie), start, facing)]
        while heap:
            turns, _, cell, heading = heapq.heappop(heap)
            if turns > best[(cell, heading)]:
                continue
            if cell == goal:
                return self._unwind(parent, (cell, heading))
            for nxt in self._neighbours(cell):
                if remaining.get(nxt) != remaining[cell] - 1:
                    continue
                direction = Orientation.from_delta(nxt[0] - cell[0], nxt[1] - cell[1]).value
                cost = turns + (0 if heading == direction else 1)
                key = (nxt, direction)
                if cost < best.get(key, cost + 1):
                    best[key] = cost
                    parent[key] = (cell, heading)
                    heapq.heappush(heap, (cost, next(tie), nxt, direction))
        raise NoPathError(f"no path from {start} to {goal}")  # pragma: no cover - BFS said reachable

    def _neighbours(self, cell: Coord) -> list[Coord]:
        x, y = cell
        result = []
        for orientation in Orientation:
            dx, dy = orientation.get_coords_delta()
            nxt = (x + dx, y + dy)
            if self.is_free(nxt):
                result.append(nxt)
        return result

    @staticmethod
    def _unwind(
        parent: dict[tuple[Coord, int | None], tuple[Coord, int | None]], key: tuple[Coord, int | None]
    ) -> list[Coord]:
        path = [key[0]]
        while key in parent:
            key = parent[key]
            path.append(key[0])
        path.reverse()
        return path

    @staticmethod
    def first_leg(path: Sequence[Coord]) -> Leg:
        """The furthest tile reachable in a straight line from ``path[0]`` along ``path``.

        :raises ValueError: if the path has fewer than two tiles.
        """
        if len(path) < 2:
            raise ValueError("a leg needs a path of at least two tiles")
        step = (path[1][0] - path[0][0], path[1][1] - path[0][1])
        end = 1
        while end + 1 < len(path) and (path[end + 1][0] - path[end][0], path[end + 1][1] - path[end][1]) == step:
            end += 1
        return Leg(path[end], Orientation.from_delta(*step), end)


# ---------------------------------------------------------------------------------------------- context
@runtime_checkable
class RunnerContext(Protocol):
    """What the race states use from the agent (pytactx attribute names)."""

    x: int
    y: int
    dir: int
    checked: list[str]
    lastChecked: str
    rank: int
    nCollision: int
    map: Sequence[Sequence[int]]
    navigator: Navigator
    turn_mode: TurnMode

    @property
    def current_target(self) -> City | None: ...

    @property
    def next_action(self) -> City | None:
        """The next checkpoint to reach (no side effect), or None once the race is finished."""

    def set_target(self, target: City) -> None: ...

    def moveTowards(self, x: int, y: int) -> None: ...

    def lookAt(self, dir: int) -> None: ...

    def stop(self) -> None: ...


def _position(agent: RunnerContext) -> Coord:
    return int(agent.x), int(agent.y)


# ---------------------------------------------------------------------------------------------- states
class _RunnerState(AbcState):
    """Common helpers of the race states."""

    def _hand_over(self, state: StateRef, agent: RunnerContext) -> None:
        """Switch to ``state`` and let it act in this same update (no update is lost on transitions)."""
        self.switch_state(state)
        self.machine.handle()

    @staticmethod
    def _send_move(agent: RunnerContext, end: Coord, direction: Orientation) -> None:
        if agent.turn_mode is not TurnMode.NONE and agent.dir != direction.value:
            agent.lookAt(direction.value)  # free turn: the move below starts in the same tick
        agent.moveTowards(*end)


class OrientateState(_RunnerState):
    """Pick the next target, plan the path from here and start its first straight leg."""

    def handle(self, agent: RunnerContext) -> None:
        if agent.rank > 0:
            return self._hand_over(FinishedState, agent)
        target = agent.next_action
        if target is None:
            return self._hand_over(FinishedState, agent)
        if target != agent.current_target:
            self._log.info("next target: %s", target)
            agent.set_target(target)
        name, tx, ty = target
        here = _position(agent)
        if here == (tx, ty):  # standing on a checkpoint that still has to be entered (START)
            return self._hand_over(UnstuckState, agent)
        agent.navigator.sync(agent.map)
        leg = agent.navigator.first_leg(agent.navigator.plan(here, (tx, ty), agent.dir))
        agent.navigator.leg = leg
        if agent.turn_mode is TurnMode.SEPARATE and agent.dir != leg.direction.value:
            self._log.debug("turning %s before moving to %s", leg.direction.name, name)
            agent.lookAt(leg.direction.value)
            return None
        self._log.debug("leg to %s via %s (%s, %d tiles)", name, leg.end, leg.direction.name, leg.length)
        self._send_move(agent, leg.end, leg.direction)
        self.switch_state(DeliverState)
        return None


class DeliverState(_RunnerState):
    """Walk the current leg; hand over to ORIENTATE at its end, on arrival, or to re-plan when blocked."""

    def __init__(self, machine: StateMachine | None = None) -> None:
        super().__init__(machine)
        self._collisions = 0
        self._last_position: Coord = (-1, -1)
        self._still = 0

    def on_enter(self, agent: RunnerContext) -> None:
        self._collisions = agent.nCollision
        self._last_position = _position(agent)
        self._still = 0

    def handle(self, agent: RunnerContext) -> None:
        if agent.rank > 0:
            return self._hand_over(FinishedState, agent)
        if agent.next_action != agent.current_target:
            self._log.info("checkpoint %s reached (checked: %s)", agent.current_target, agent.checked)
            return self._hand_over(OrientateState, agent)
        leg = agent.navigator.leg
        here = _position(agent)
        if leg is None or here == leg.end:
            return self._hand_over(OrientateState, agent)
        if agent.nCollision > self._collisions:
            dx, dy = Orientation(agent.dir).get_coords_delta()
            agent.navigator.block((here[0] + dx, here[1] + dy))
            return self._hand_over(OrientateState, agent)
        if here == self._last_position:
            self._still += 1
            if self._still >= STILL_LIMIT:
                self._log.warning("no progress for %d updates at %s, planning again", self._still, here)
                return self._hand_over(OrientateState, agent)
        else:
            self._last_position, self._still = here, 0
        agent.moveTowards(*leg.end)  # idempotent; recovers a lost request
        return None


class UnstuckState(_RunnerState):
    """Step one tile aside, then let ORIENTATE come back: entering a tile is what checks it."""

    def __init__(self, machine: StateMachine | None = None) -> None:
        super().__init__(machine)
        self._origin: Coord = (-1, -1)
        self._aside: Coord = (-1, -1)

    def on_enter(self, agent: RunnerContext) -> None:
        self._origin = _position(agent)
        agent.navigator.sync(agent.map)
        facing = Orientation(agent.dir)
        # Prefer the tile in front (no turn), then the others.
        for orientation in (facing, *(o for o in Orientation if o is not facing)):
            dx, dy = orientation.get_coords_delta()
            aside = (self._origin[0] + dx, self._origin[1] + dy)
            if agent.navigator.is_free(aside):
                self._aside = aside
                self._log.info("stepping aside from %s to %s", self._origin, aside)
                return
        raise NoPathError(f"no free tile around {self._origin}")

    def handle(self, agent: RunnerContext) -> None:
        if agent.rank > 0:
            return self._hand_over(FinishedState, agent)
        if _position(agent) != self._origin:
            return self._hand_over(OrientateState, agent)
        direction = Orientation.from_delta(self._aside[0] - self._origin[0], self._aside[1] - self._origin[1])
        self._send_move(agent, self._aside, direction)
        return None


class FinishedState(_RunnerState):
    """Race finished: stop the agent's loop."""

    def on_enter(self, agent: RunnerContext) -> None:
        self._log.info("race finished, rank %s (checked %s)", agent.rank, agent.checked)
        agent.stop()

    def handle(self, agent: RunnerContext) -> None:
        agent.stop()


OrientateState.transitions = frozenset({DeliverState, UnstuckState, FinishedState})
DeliverState.transitions = frozenset({OrientateState, FinishedState})
UnstuckState.transitions = frozenset({OrientateState, FinishedState})
FinishedState.transitions = frozenset()


class RunnerStateEnum(BaseStateEnum):
    ORIENTATE = OrientateState  # plan the path and start the next straight leg (facing it)
    DELIVER = DeliverState  # walk the leg until its end, a checkpoint, or a collision
    UNSTUCK = UnstuckState  # on a checkpoint that must be entered again (START): step aside and back
    FINISHED = FinishedState  # race finished: stop


def build_state_machine() -> EasyStateMachine:
    """A state machine with every race state, starting in ORIENTATE (pass it to ``set_state_machine``)."""
    return EasyStateMachine(RunnerStateEnum.ORIENTATE, list(RunnerStateEnum))
