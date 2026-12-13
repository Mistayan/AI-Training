"""The real combat bot (pytactx over MQTT) against a server-side dummy on the virtual arena."""

from __future__ import annotations

import time

import pytest

from arena.dummies import DummyBot
from arena.engine import Mode
from config import Settings
from src.bot_de_combat.Guard import FighterAgent
from src.bot_de_combat.training import heuristic_decision

pytestmark = pytest.mark.integration


def test_fighter_kills_a_passive_dummy(broker, make_server) -> None:
    dummy = DummyBot("dummy-1", seed=1, move_chance=0.0, aggressive=False)
    server = make_server(
        mode=Mode.COMBAT, columns=10, rows=10, seed=11, tick_seconds=0.05, respawn=False,
        server_kwargs={"dummies": [dummy]},
    )
    server.start()
    settings = Settings(
        robot_id="fighter", arena=server.name, username="u", password="p",
        broker_address=broker.host, broker_port=broker.port, verbosity=0,
    )
    bot = FighterAgent(settings=settings, decider=heuristic_decision, seed=1)
    try:
        with server.lock:
            server.arena.place_player("dummy-1", 7, 7)
            server.arena.place_player("fighter", 1, 2)
        lives: list[int] = []
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            bot.update(False)
            with server.lock:
                lives.append(server.arena.player_state("dummy-1")["life"])
            if lives[-1] <= 0:
                break
            time.sleep(0.05)
        assert min(lives) < 100, "the dummy was never hit"
        assert lives[-1] <= 0, f"the dummy survived with {lives[-1]} life"
        with server.lock:
            state = server.arena.player_state("fighter")
        assert state["nKill"] == 1
        assert state["life"] == 100  # the dummy never fires
    finally:
        bot.disconnect()
