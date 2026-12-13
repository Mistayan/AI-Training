"""Race agent following the shortest tour (TSP on grid path lengths)."""

from __future__ import annotations

import logging

from config import Settings
from src.bot_de_course.runner_agent import RunnerAgent, plan_route
from src.bot_de_course.state_machine_config import TurnMode
from src.utils.algo.ISolver import ISolver

__all__ = ["SmartRunner"]

_log = logging.getLogger(__name__)


class SmartRunner(RunnerAgent):
    """:class:`RunnerAgent` whose route is the shortest closed tour from START (see :func:`plan_route`)."""

    def __init__(
        self,
        id: str | None = None,
        settings: Settings | None = None,
        *,
        solver: type[ISolver] | None = None,
        turn_mode: TurnMode = TurnMode.COMBINED,
        wait_arena: bool = True,
    ) -> None:
        """
        :param solver: TSP solver class; default: the best one for the size (exact up to 13 checkpoints).
        :raises UnreachableCheckpointError: if a checkpoint cannot be reached on the arena map.
        """
        self._solver = solver
        super().__init__(id, settings, turn_mode=turn_mode, wait_arena=wait_arena)

    def init_path(self, solver: type[ISolver] | None = None) -> None:
        """(Re)compute the tour, with ``solver`` if given (it then becomes the default)."""
        self._solver = solver or self._solver
        _log.info("Using solver: %s", self._solver.__name__ if self._solver else "auto")
        self._route = plan_route(self._checkpoints, self.known_grid, self._solver)
