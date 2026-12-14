"""Finite state machine driving an agent's behaviours."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Iterable

from src.utils.state_machine.states import AbcState, BaseStateEnum, StateRef

__all__ = ["EasyStateMachine", "InvalidTransitionError", "StateMachine", "StateMachineError", "UnknownStateError"]

_log = logging.getLogger(__name__)


class StateMachineError(RuntimeError):
    """Base error for state machine misuse."""


class UnknownStateError(StateMachineError, KeyError):
    """The requested state is not registered."""


class InvalidTransitionError(StateMachineError):
    """The current state's ``transitions`` forbid the requested target."""


def _resolve(state: StateRef) -> type[AbcState]:
    """Return the state class behind a class or ``BaseStateEnum`` member; ``TypeError`` otherwise."""
    cls = state.value if isinstance(state, BaseStateEnum) else state
    if not (isinstance(cls, type) and issubclass(cls, AbcState)):
        raise TypeError(f"Expected an AbcState subclass or a BaseStateEnum member, got {state!r}")
    return cls


class StateMachine:
    """Finite state machine: one registered instance per exact state class.

    Transitions apply immediately (``on_exit`` of the old state, then ``on_enter`` of the new one,
    both only when a context is set); the new state's ``handle`` runs at the next :meth:`handle`.
    Not thread-safe: it is meant to be driven by the single-threaded agent loop.
    """

    def __init__(self, context: object | None = None, history_size: int = 32) -> None:
        if history_size < 1:
            raise ValueError("history_size must be >= 1")
        self._context = context
        self._states: dict[type[AbcState], AbcState] = {}
        self._actual: AbcState | None = None
        self._previous: AbcState | None = None
        self._history: deque[type[AbcState]] = deque(maxlen=history_size)
        self._entered = False  # whether the current state's on_enter ran (it needs a context)
        self._exiting = False  # True while an on_exit hook runs

    def set_context(self, context: object) -> None:
        """Set the object (usually the agent) passed to the states' hooks and ``handle``."""
        _log.debug("Setting context to %s", type(context).__name__)
        self._context = context
        if self._actual is not None and not self._entered:
            # The initial state was set before the context existed: enter it now.
            self._entered = True
            self._actual.on_enter(context)

    @property
    def context(self) -> object | None:
        """The current context, or None if not set yet."""
        return self._context

    def add_state(self, state: AbcState) -> None:
        """Register ``state`` and bind it to this machine; ``ValueError`` if its class is already registered."""
        cls = type(state)
        if cls in self._states:
            raise ValueError(f"A state of class {cls.__name__} is already registered")
        state.set_context(self)
        self._states[cls] = state
        _log.debug("Registered state %s", cls.__name__)

    def get_state(self, state: StateRef) -> AbcState:
        """Return the registered instance for ``state``; ``UnknownStateError`` if not registered."""
        cls = _resolve(state)
        try:
            return self._states[cls]
        except KeyError:
            raise UnknownStateError(f"State {cls.__name__} is not registered") from None

    def set_actual_state(self, state: StateRef) -> None:
        """Switch to ``state`` now. Switching to the current state is a no-op.

        Raises ``UnknownStateError`` if not registered, ``InvalidTransitionError`` if the current
        state's ``transitions`` forbid it. Exceptions raised by hooks propagate.
        """
        if self._exiting:
            raise StateMachineError("cannot switch state from an on_exit hook (switch from on_enter or handle)")
        new = self.get_state(state)
        old = self._actual
        if new is old:
            return
        if old is not None and old.transitions is not None and type(new) not in old.transitions:
            raise InvalidTransitionError(f"Transition {type(old).__name__} -> {type(new).__name__} is not allowed")
        _log.debug("Transition %s -> %s", type(old).__name__ if old else None, type(new).__name__)
        if old is not None and self._entered and self._context is not None:
            self._exiting = True
            try:
                old.on_exit(self._context)
            finally:
                self._exiting = False
        self._previous = old
        self._actual = new
        self._history.append(type(new))
        self._entered = self._context is not None
        if self._entered:
            new.on_enter(self._context)

    @property
    def actual_state(self) -> AbcState | None:
        """The current state, or None before the first transition."""
        return self._actual

    @property
    def previous_state(self) -> AbcState | None:
        """The state active before the last transition, or None."""
        return self._previous

    @property
    def history(self) -> tuple[type[AbcState], ...]:
        """Classes of the states entered, most recent last (bounded by ``history_size``)."""
        return tuple(self._history)

    def handle(self) -> None:
        """Run the current state's ``handle(context)``; ``StateMachineError`` if no context or no state."""
        if self._context is None:
            raise StateMachineError("No context set; call set_context() first")
        if self._actual is None:
            raise StateMachineError("No actual state; call set_actual_state() first")
        self._actual.handle(self._context)


class EasyStateMachine(StateMachine):
    """StateMachine built in one call: instantiates and registers ``states``, then enters ``initial_state``.

    The initial state is registered automatically if it is missing from ``states``.
    """

    def __init__(
        self,
        initial_state: StateRef,
        states: Iterable[StateRef],
        context: object | None = None,
        history_size: int = 32,
    ) -> None:
        super().__init__(context=context, history_size=history_size)
        for state in states:
            self.add_state(_resolve(state)(self))
        initial_cls = _resolve(initial_state)
        if initial_cls not in self._states:
            self.add_state(initial_cls(self))
        self.set_actual_state(initial_cls)
