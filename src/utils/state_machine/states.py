"""State base classes used by :class:`~src.utils.state_machine.state_machine.StateMachine`."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from src.utils.state_machine.state_machine import StateMachine

__all__ = ["AbcState", "BaseStateEnum", "IState", "MemoryState", "StateRef"]


class BaseStateEnum(Enum):
    """Base enum for state registries: each member's value is an ``AbcState`` subclass."""


class IState(ABC):
    """Minimal state interface."""

    @abstractmethod
    def handle(self, agent: Any) -> None:
        """Perform this state's action on ``agent`` (the machine's context)."""


class AbcState(IState, ABC):
    """Base state bound to a :class:`StateMachine`.

    Subclasses implement :meth:`handle` and may override :meth:`on_enter` / :meth:`on_exit`.
    ``transitions`` restricts the states this one may switch to (``None`` = any registered state).
    """

    transitions: ClassVar[frozenset[type[AbcState]] | None] = None

    def __init__(self, machine: StateMachine | None = None) -> None:
        super().__init__()
        self._log = logging.getLogger(f"{__name__}.{type(self).__name__}")
        self._machine: StateMachine | None = machine

    @property
    def machine(self) -> StateMachine:
        """The owning machine; ``RuntimeError`` if not bound yet."""
        if self._machine is None:
            raise RuntimeError(f"{type(self).__name__} is not bound to a state machine")
        return self._machine

    def set_context(self, machine: StateMachine) -> None:
        """Bind this state to ``machine`` (kept for compatibility; called by ``StateMachine.add_state``)."""
        self._log.debug("Binding %s to %s", type(self).__name__, type(machine).__name__)
        self._machine = machine

    def switch_state(self, state: StateRef) -> None:
        """Ask the machine to switch to ``state`` (a state class or a ``BaseStateEnum`` member)."""
        self._log.debug("Switching state to %s", state)
        self.machine.set_actual_state(state)

    def on_enter(self, agent: Any) -> None:
        """Called when the machine enters this state. Default: no-op."""

    def on_exit(self, agent: Any) -> None:
        """Called when the machine leaves this state. Default: no-op."""

    @abstractmethod
    def handle(self, agent: Any) -> None:
        """Perform this state's action on ``agent``."""


class MemoryState(AbcState, ABC):
    """State that can wait for a ``refresh`` after sending an action to the game server.

    ``handle()`` implementations check :attr:`wait`, call :meth:`performed` after acting,
    and something external calls :meth:`refresh` when the next action may be sent.
    """

    def __init__(self, machine: StateMachine | None = None) -> None:
        super().__init__(machine)
        self._wait = False

    @property
    def wait(self) -> bool:
        """True while the state is waiting for a refresh."""
        return self._wait

    def refresh(self) -> None:
        """Allow the next action to be performed."""
        self._log.debug("Refreshing: next action will be performed")
        self._wait = False

    def performed(self) -> None:
        """Mark the action as sent; wait for a refresh."""
        self._log.debug("Performed action, awaiting refresh")
        self._wait = True

    def switch_state(self, state: StateRef) -> None:
        """Refresh first, so this state acts immediately when re-entered, then switch."""
        self.refresh()
        super().switch_state(state)


StateRef = type[AbcState] | BaseStateEnum
"""A state class, or a ``BaseStateEnum`` member whose value is a state class."""
