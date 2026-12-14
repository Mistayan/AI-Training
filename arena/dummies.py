"""Built-in opponents driven by the arena server itself (no MQTT).

A :class:`DummyBot` reads its own state from the engine and returns a request dict, which the
server feeds to :meth:`arena.engine.Arena.handle_request` like any network request.
Behaviour: fire while an enemy is in the line of fire; turn towards an enemy that is aligned and
within fire range; otherwise random walk. A dummy reacts ``reaction_ticks`` ticks after an enemy
lines up, like a network client that sees the state one or two ticks late: without that delay a
server-side dummy always shoots first and no remote bot can ever win a face-off.
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from typing import Any

from arena.engine import Arena

# dir -> (dx, dy), same convention as the engine: 0 EAST, 1 NORTH, 2 WEST, 3 SOUTH.
_DELTAS: tuple[tuple[int, int], ...] = ((1, 0), (0, -1), (-1, 0), (0, 1))


def _sign(v: int) -> int:
    return (v > 0) - (v < 0)


class DummyBot:
    """Simple server-side opponent.

    ``move_chance``: probability per tick of picking a new random step when idle.
    ``aggressive``: when False the bot never fires (useful as a moving target).
    ``reaction_ticks``: consecutive ticks an enemy must stay lined up before the dummy turns and fires.
    """

    def __init__(
        self,
        player_id: str,
        seed: int | None = None,
        move_chance: float = 0.3,
        aggressive: bool = True,
        reaction_ticks: int = 2,
    ) -> None:
        if not 0.0 <= move_chance <= 1.0:
            raise ValueError(f"move_chance must be in [0, 1], got {move_chance!r}")
        if reaction_ticks < 0:
            raise ValueError(f"reaction_ticks must be >= 0, got {reaction_ticks!r}")
        self.reaction_ticks = reaction_ticks
        self._seen_for = 0  # consecutive ticks with an enemy lined up
        self.player_id = player_id
        self.move_chance = move_chance
        self.aggressive = aggressive
        self._rng = random.Random(seed)

    def decide(self, arena: Arena) -> dict[str, Any]:
        """Request for the next tick (empty dict when there is nothing to do or the bot is dead)."""
        state = arena.player_state(self.player_id)
        if state["life"] <= 0:
            return {}
        request: dict[str, Any] = {}
        if self.aggressive:
            target_dir = self._aligned_enemy_dir(state, arena.config.fire_range)
            in_sight = state["d"] > 0 or target_dir is not None
            self._seen_for = self._seen_for + 1 if in_sight else 0
            if in_sight and self._seen_for > self.reaction_ticks:
                return {"fire": True} if state["d"] > 0 else {"dir": target_dir, "fire": True}
            if state["fire"]:
                request["fire"] = False
            if in_sight:
                return request  # still reacting: hold position
        if self._rng.random() < self.move_chance:
            dx, dy = self._rng.choice(_DELTAS)
            request["dx"], request["dy"] = dx, dy
        return request

    @staticmethod
    def _aligned_enemy_dir(state: Mapping[str, Any], fire_range: int) -> int | None:
        """Direction of the nearest visible enemy on the same row/column within ``fire_range``, or None."""
        best: tuple[int, int] | None = None  # (distance, dir)
        for enemy in state["range"].values():
            dx, dy = enemy["x"] - state["x"], enemy["y"] - state["y"]
            if (dx == 0) == (dy == 0):  # same tile or not aligned
                continue
            dist = abs(dx) + abs(dy)
            if dist > fire_range:
                continue
            direction = _DELTAS.index((_sign(dx), _sign(dy)))
            if best is None or dist < best[0]:
                best = (dist, direction)
        return None if best is None else best[1]
