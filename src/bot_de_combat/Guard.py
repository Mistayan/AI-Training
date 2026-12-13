"""The combat bot: a :class:`~src.utils.pytactx.generic_agents.StateAgent` driven by the combat states.

Every update, :func:`~src.bot_de_combat.behavior.Behavior.apply_plan` picks the state from the decisions about the
visible enemies (trained :class:`~src.bot_de_combat.training.DecisionModel` when ``models/decision.joblib`` exists,
else :func:`~src.bot_de_combat.training.heuristic_decision`), then the state acts and pytactx sends the requests.
Friends are recognised by name, never by LED colour.
"""

from __future__ import annotations

import logging
import os
import random
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from config import Settings, base_dir
from src.bot_de_combat.behavior.Behavior import (
    Coord,
    Decider,
    apply_plan,
    build_state_machine,
)
from src.bot_de_combat.training import FIRE_RANGE, Decision, DecisionModel, heuristic_decision
from src.utils.pytactx.generic_agents import StateAgent

_log = logging.getLogger(__name__)

DEFAULT_MODEL_PATH: Path = base_dir / "models" / "decision.joblib"


def load_decider(model_path: str | os.PathLike[str] | None = DEFAULT_MODEL_PATH) -> Decider:
    """Decision function: the trained model at ``model_path`` if the file exists, else the heuristic.

    :raises ValueError: if the file exists but is not a usable decision model (see :meth:`DecisionModel.load`).
    """
    if model_path is not None and Path(model_path).is_file():
        model = DecisionModel.load(model_path)
        _log.info("Using the decision model %s", model_path)
        return model.decide
    _log.info("No decision model at %s: using the heuristic", model_path)
    return heuristic_decision


class FighterAgent(StateAgent):
    """Battle-royale bot (last one standing). Implements the :class:`~src.bot_de_combat.behavior.Behavior.Fighter`
    protocol on top of pytactx."""

    def __init__(
        self,
        id: str | None = None,
        settings: Settings | None = None,
        *,
        friends: Iterable[str] = (),
        waypoints: Iterable[Coord] = (),
        assist: str | None = None,
        decider: Decider | None = None,
        model_path: str | os.PathLike[str] | None = DEFAULT_MODEL_PATH,
        seed: int | None = None,
        wait_arena: bool = True,
    ) -> None:
        """
        :param id: player name (overrides ``settings.robot_id``).
        :param settings: connection settings, default :meth:`Settings.from_env`.
        :param friends: names of the players never to shoot.
        :param waypoints: patrol tiles ``(x, y)``, visited in a loop; random reachable tiles when empty.
        :param assist: name of a friend to follow (ASSIST state); it is added to ``friends``.
        :param decider: ``(me, enemy) -> Decision``; default :func:`load_decider` of ``model_path``.
        :param seed: seed of the random patrol.
        """
        self.friends: frozenset[str] = frozenset(friends) | ({assist} if assist else frozenset())
        self.waypoints: list[Coord] = [(int(x), int(y)) for x, y in waypoints]
        self.assist: str | None = assist
        self.target: str | None = None
        self.last_seen: Coord | None = None
        self.fire_range: int = FIRE_RANGE
        self.rng = random.Random(seed)
        self._decider: Decider = decider if decider is not None else load_decider(model_path)
        super().__init__(id, settings, wait_arena=wait_arena)
        self.set_state_machine(build_state_machine())

    @property
    def name(self) -> str:
        return self.settings.robot_id

    def decide(self, me: Mapping[str, Any], enemy: Mapping[str, Any]) -> Decision:
        return self._decider(me, enemy)

    def _onUpdated(self, *args: Any, **kwargs: Any) -> None:
        """Choose the state for this update, then let it act (``StateAgent``) and send the requests (pytactx)."""
        machine = self.state_machine
        if machine is not None and self.life > 0:
            apply_plan(machine, self)
        super()._onUpdated(*args, **kwargs)


Bot = FighterAgent
"""Backward-compatible name."""
