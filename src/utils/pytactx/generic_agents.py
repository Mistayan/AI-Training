"""Base classes of the bots, on top of :class:`pytactx.agent.Agent`.

- :class:`BaseAgent` connects with explicit :class:`config.Settings` (never prompts) and runs the update loop.
- :class:`StateAgent` lets a :class:`StateMachine` decide what to do on every update.
- :class:`TargetAgent` adds a current target and the list of visited targets (race, mazes...).
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from config import Settings
from src.utils.algo.ISolver import City
from src.utils.pytactx.safe_import import import_pytactx
from src.utils.state_machine import StateMachine

_log = logging.getLogger(__name__)

Agent = import_pytactx("pytactx.agent").Agent

#: pytactx uploads the sources found next to a ``main.py`` up to 3 folders above ``sourcesdir``.
#: Pointing it at this package (no ``main.py`` around) means nothing is uploaded.
_NO_SOURCES_DIR = str(Path(__file__).resolve().parent)


class BaseAgent(Agent):
    """An agent connected to the arena described by ``settings``."""

    def __init__(self, id: str | None = None, settings: Settings | None = None, *, wait_arena: bool = True) -> None:
        """
        :param id: player name; overrides ``settings.robot_id``.
        :param settings: connection settings; default :meth:`Settings.from_env` (``.env`` + environment).
        :param wait_arena: block until the arena sent its first state.
        :raises config.ConfigError: if settings are missing.
        """
        settings = settings or Settings.from_env()
        if id:
            settings = settings.with_robot_id(id)
        self.settings = settings
        self._running = False
        _log.info("Connecting %s to %s:%s (arena %s)", settings.robot_id, settings.broker_address,
                  settings.broker_port, settings.arena)
        super().__init__(
            playerId=settings.robot_id,
            arena=settings.arena,
            username=settings.username,
            password=settings.password,
            server=settings.broker_address,
            port=settings.broker_port,
            imgOutputPath=None,
            autoconnect=True,
            waitArenaConnection=wait_arena,
            verbosity=settings.verbosity,
            robotId="_",
            welcomePrint=False,
            sourcesdir=_NO_SOURCES_DIR,
        )

    @property
    def running(self) -> bool:
        return self._running

    def go(self, max_updates: int | None = None, period: float = 0.1) -> None:
        """Call :meth:`update` every ``period`` seconds until the agent dies, is disconnected,
        :meth:`stop` is called, or ``max_updates`` updates were made."""
        self._running = True
        count = 0
        reason = "stop() called"
        try:
            while self._running:
                if self.life <= 0:
                    reason = "dead"
                    break
                if not self.isConnectedToArena():
                    reason = "disconnected from the arena"
                    break
                if max_updates is not None and count >= max_updates:
                    reason = f"{max_updates} updates done"
                    break
                started = time.monotonic()
                self.update(False)
                count += 1
                time.sleep(max(0.0, period - (time.monotonic() - started)))
        finally:
            self._running = False
        level = logging.WARNING if reason == "disconnected from the arena" else logging.INFO
        _log.log(level, "%s stopped after %d updates: %s (life=%s)", self.settings.robot_id, count, reason, self.life)

    def stop(self) -> None:
        """Ask :meth:`go` to return after the current update."""
        self._running = False


class StateAgent(BaseAgent, ABC):
    """An agent whose behaviour is a :class:`StateMachine`; call :meth:`set_state_machine` before :meth:`go`."""

    def __init__(self, id: str | None = None, settings: Settings | None = None, *, wait_arena: bool = True) -> None:
        self._state_machine: StateMachine | None = None
        super().__init__(id, settings, wait_arena=wait_arena)

    @property
    def state_machine(self) -> StateMachine | None:
        return self._state_machine

    def set_state_machine(self, state_machine: StateMachine) -> None:
        """Use ``state_machine`` to drive this agent (it becomes the machine's context)."""
        if not isinstance(state_machine, StateMachine):
            raise TypeError(f"expected a StateMachine, got {type(state_machine).__name__}")
        self._state_machine = state_machine
        state_machine.set_context(self)

    def _onUpdated(self, *args: Any, **kwargs: Any) -> None:
        """Called by pytactx on every :meth:`update`: let the current state act, then send the requests.

        pytactx's own ``_onUpdated`` flushes the request buffer, so it must run after the state machine.
        """
        if self._state_machine is not None and self._state_machine.actual_state is not None:
            self._state_machine.handle()
        super()._onUpdated(*args, **kwargs)


class TargetAgent(StateAgent, ABC):
    """An agent with location-based behaviours: it walks towards ``current_target`` and remembers visits."""

    def __init__(self, id: str | None = None, settings: Settings | None = None, *, wait_arena: bool = True) -> None:
        self._current_target: City | None = None
        self._visited: dict[str, float] = {}
        super().__init__(id, settings, wait_arena=wait_arena)

    @property
    def current_target(self) -> City | None:
        return self._current_target

    def set_target(self, target: City) -> None:
        """Set the target that location-based states walk to."""
        if target != self._current_target:
            _log.debug("target -> %s", target)
            self._current_target = target

    def add_visited(self, name: str) -> None:
        """Remember that ``name`` was reached (first visit time is kept)."""
        self._visited.setdefault(name, time.monotonic())

    @property
    def visited(self) -> tuple[str, ...]:
        """Names of the visited targets, in visiting order."""
        return tuple(self._visited)

    @property
    @abstractmethod
    def next_action(self) -> Any:
        """The next thing to do (e.g. the next target); defined by each bot."""
