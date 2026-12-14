from __future__ import annotations

from typing import Any, ClassVar

import pytest

from src.utils.state_machine import (
    AbcState,
    BaseStateEnum,
    EasyStateMachine,
    InvalidTransitionError,
    MemoryState,
    StateMachine,
    StateMachineError,
    UnknownStateError,
)


class Agent:
    def __init__(self) -> None:
        self.calls: list[str] = []


class Recording(AbcState):
    def on_enter(self, agent: Any) -> None:
        agent.calls.append(f"enter {type(self).__name__}")

    def on_exit(self, agent: Any) -> None:
        agent.calls.append(f"exit {type(self).__name__}")

    def handle(self, agent: Any) -> None:
        agent.calls.append(f"handle {type(self).__name__}")


class A(Recording):
    pass


class B(Recording):
    pass


class SubA(A):
    pass


class OnlyToB(Recording):
    transitions: ClassVar[frozenset[type[AbcState]] | None] = frozenset({B})


class Mem(MemoryState):
    def handle(self, agent: Any) -> None:
        self.performed()


class States(BaseStateEnum):
    A = A
    B = B


def make(*classes: type[AbcState], context: object | None = None, history_size: int = 32) -> StateMachine:
    sm = StateMachine(context=context, history_size=history_size)
    for cls in classes:
        sm.add_state(cls(sm))
    return sm


def test_add_state_binds_and_rejects_duplicates() -> None:
    sm = make(A)
    assert sm.get_state(A).machine is sm
    with pytest.raises(ValueError):
        sm.add_state(A())


def test_unbound_state_machine_property_raises() -> None:
    with pytest.raises(RuntimeError):
        _ = A().machine


def test_enum_and_class_refs_resolve_to_same_instance() -> None:
    sm = make(A, B)
    assert sm.get_state(States.A) is sm.get_state(A)
    sm.set_actual_state(States.B)
    assert isinstance(sm.actual_state, B)


def test_unknown_state_and_bad_ref() -> None:
    sm = make(A)
    with pytest.raises(UnknownStateError):
        sm.set_actual_state(B)
    with pytest.raises(KeyError):
        sm.get_state(States.B)
    with pytest.raises(TypeError):
        sm.set_actual_state("A")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        sm.set_actual_state(A(sm))  # type: ignore[arg-type]


def test_subclass_and_parent_are_distinct() -> None:
    agent = Agent()
    sm = make(A, SubA, context=agent)
    assert type(sm.get_state(A)) is A
    assert type(sm.get_state(SubA)) is SubA
    sm.set_actual_state(SubA)
    sm.handle()
    assert agent.calls == ["enter SubA", "handle SubA"]


def test_transitions_whitelist() -> None:
    sm = make(OnlyToB, A, B)
    sm.set_actual_state(OnlyToB)
    with pytest.raises(InvalidTransitionError):
        sm.set_actual_state(A)
    assert isinstance(sm.actual_state, OnlyToB)
    sm.set_actual_state(B)
    assert isinstance(sm.actual_state, B)


def test_hook_order_and_deferred_handle() -> None:
    agent = Agent()
    sm = make(A, B, context=agent)
    sm.set_actual_state(A)
    agent.calls.clear()
    sm.get_state(A).switch_state(States.B)
    assert agent.calls == ["exit A", "enter B"]
    sm.handle()
    assert agent.calls == ["exit A", "enter B", "handle B"]


def test_switch_to_current_state_is_noop() -> None:
    agent = Agent()
    sm = make(A, context=agent)
    sm.set_actual_state(A)
    sm.set_actual_state(A)
    assert agent.calls == ["enter A"]
    assert sm.history == (A,)


def test_no_hooks_without_context() -> None:
    sm = make(A, B)
    sm.set_actual_state(A)
    sm.set_actual_state(B)
    agent = Agent()
    sm.set_context(agent)
    assert sm.context is agent
    # No hook ran while there was no context; the current state is entered once the context arrives.
    assert agent.calls == ["enter B"]
    sm.handle()
    assert agent.calls == ["enter B", "handle B"]


def test_hook_exception_propagates() -> None:
    class Boom(Recording):
        def on_enter(self, agent: Any) -> None:
            raise ZeroDivisionError

    sm = make(A, Boom, context=Agent())
    with pytest.raises(ZeroDivisionError):
        sm.set_actual_state(Boom)


def test_history_is_bounded_and_previous_state() -> None:
    sm = make(A, B, history_size=3)
    assert sm.previous_state is None
    for cls in (A, B, A, B):
        sm.set_actual_state(cls)
    assert sm.history == (B, A, B)
    assert sm.previous_state is sm.get_state(A)
    assert sm.actual_state is sm.get_state(B)


def test_handle_errors() -> None:
    sm = make(A)
    sm.set_actual_state(A)
    with pytest.raises(StateMachineError):
        sm.handle()
    sm2 = make(A, context=Agent())
    with pytest.raises(StateMachineError):
        sm2.handle()


def test_memory_state_refreshes_on_switch() -> None:
    sm = make(Mem, A, context=Agent())
    sm.set_actual_state(Mem)
    mem = sm.get_state(Mem)
    assert isinstance(mem, Mem)
    assert not mem.wait
    sm.handle()
    assert mem.wait
    mem.switch_state(A)
    assert not mem.wait
    assert isinstance(sm.actual_state, A)


def test_easy_state_machine_auto_adds_initial_state() -> None:
    agent = Agent()
    sm = EasyStateMachine(initial_state=States.A, states=[B], context=agent)
    assert isinstance(sm.actual_state, A)
    assert sm.get_state(B).machine is sm
    assert agent.calls == ["enter A"]


def test_easy_state_machine_legacy_usage() -> None:
    sm = EasyStateMachine(initial_state=States.A, states=[States.A.value, States.B.value])
    agent = Agent()
    sm.set_context(agent)
    sm.get_state(A).switch_state(States.B.value)
    sm.handle()
    assert agent.calls == ["enter A", "exit A", "enter B", "handle B"]


def test_initial_state_entered_when_context_set_later() -> None:
    calls: list[str] = []

    class First(AbcState):
        def on_enter(self, agent: object) -> None:
            calls.append("enter")

        def handle(self, agent: object) -> None:
            calls.append("handle")

    machine = EasyStateMachine(First, [First])
    assert calls == []
    machine.set_context(object())
    machine.set_context(object())  # entering happens once
    machine.handle()
    assert calls == ["enter", "handle"]


def test_switching_from_on_exit_is_refused_instead_of_recursing() -> None:
    class Leaving(AbcState):
        def on_exit(self, agent: object) -> None:
            self.switch_state(Elsewhere)

        def handle(self, agent: object) -> None: ...

    class Target(AbcState):
        def handle(self, agent: object) -> None: ...

    class Elsewhere(AbcState):
        def handle(self, agent: object) -> None: ...

    machine = EasyStateMachine(Leaving, [Leaving, Target, Elsewhere], context=object())
    with pytest.raises(StateMachineError, match="on_exit"):
        machine.set_actual_state(Target)
    assert isinstance(machine.actual_state, Leaving)
    with pytest.raises(StateMachineError, match="on_exit"):  # guard reset: same clear error, no RecursionError
        machine.set_actual_state(Target)
