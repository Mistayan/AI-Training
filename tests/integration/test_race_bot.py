"""The real race bot (pytactx client over MQTT) against the virtual arena server."""

from __future__ import annotations

import time

import pytest

from arena.engine import Mode
from config import Settings
from src.bot_de_course.smart_runner import SmartRunner
from src.bot_de_course.state_machine_config import FinishedState, build_state_machine

pytestmark = pytest.mark.integration

TIMEOUT_S = 40.0


@pytest.mark.parametrize("walls", [0.0, 0.2])
def test_smart_runner_finishes_the_race(broker, make_server, walls: float) -> None:
    server = make_server(mode=Mode.RACE, columns=12, rows=12, n_checkpoints=5, wall_density=walls, seed=4)
    server.start()
    settings = Settings(robot_id="racer", arena=server.name, username="u", password="p",
                        broker_address=broker.host, broker_port=broker.port, verbosity=0)
    agent = SmartRunner(settings=settings)
    try:
        agent.set_state_machine(build_state_machine())
        started = time.monotonic()
        agent.go(max_updates=int(TIMEOUT_S / 0.1))
        elapsed = time.monotonic() - started
        assert agent.rank == 1, f"race not finished in {elapsed:.1f} s (checked {agent.checked})"
        assert isinstance(agent.state_machine.actual_state, FinishedState)
        assert sorted(agent.checked) == sorted(agent.game["checkpoints"])
        with server.lock:
            state = server.arena.player_state("racer")
        assert state["rank"] == 1 and state["score"] == 1000
    finally:
        agent.disconnect()
