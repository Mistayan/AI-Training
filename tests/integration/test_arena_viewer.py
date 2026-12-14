"""Integration tests for the read-only MQTT arena viewer against a live ArenaServer."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from arena.dummies import DummyBot
from arena.engine import Mode
from arena.server import arena_state_topic, player_request_topic
from arena.viewer import ArenaSnapshot, ArenaStateStore, ArenaSubscriber

pytestmark = pytest.mark.integration


def _wait_snapshot(
    store: ArenaStateStore,
    predicate: Callable[[ArenaSnapshot], bool],
    timeout: float = 5.0,
) -> ArenaSnapshot:
    deadline = time.monotonic() + timeout
    last = store.snapshot()
    while time.monotonic() < deadline:
        last = store.snapshot()
        if predicate(last):
            return last
        time.sleep(0.03)
    raise AssertionError(f"condition not reached within {timeout} s (tick={last.tick}, players={list(last.players)})")


def test_subscriber_observes_real_and_dummy_players(broker, make_server, collector) -> None:
    dummy = DummyBot("dummy-1", seed=1, move_chance=0.0, aggressive=False)
    server = make_server(
        mode=Mode.COMBAT,
        columns=10,
        rows=10,
        wall_density=0.1,
        seed=5,
        tick_seconds=0.05,
        server_kwargs={"dummies": [dummy]},
    )
    server.start()

    store = ArenaStateStore(server.name)
    sub = ArenaSubscriber(store, broker.host, broker.port, username="spectator", password="any")
    col = collector(arena_state_topic(server.name))
    sub.start()
    try:
        assert sub.wait_subscribed(5.0)
        col.publish(player_request_topic(server.name, "hero"), {"ping": True})
        snap = _wait_snapshot(
            store,
            lambda s: (
                s.has_arena_state
                and "hero" in s.players
                and "dummy-1" in s.players
                and not s.players["hero"].from_range_only
                and not s.players["dummy-1"].from_range_only
            ),
        )
        assert snap.mode == "combat"
        assert snap.columns == 10 and snap.rows == 10

        hero = snap.players["hero"]
        dummy_pos = (snap.players["dummy-1"].x, snap.players["dummy-1"].y)
        move_delta = next(
            (dx, dy)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
            if 0 <= hero.x + dx < 10
            and 0 <= hero.y + dy < 10
            and snap.grid[hero.y + dy][hero.x + dx] == 0
            and (hero.x + dx, hero.y + dy) != dummy_pos
        )
        col.publish(player_request_topic(server.name, "hero"), {"dx": move_delta[0], "dy": move_delta[1]})
        moved = _wait_snapshot(store, lambda s: len(s.players["hero"].trail) >= 2)
        assert moved.players["hero"].trail[-1] == (hero.x + move_delta[0], hero.y + move_delta[1])

        # Viewer is strictly read-only and never appears as a player in the arena.
        with server.lock:
            assert set(server.arena.players()) == {"dummy-1", "hero"}
    finally:
        sub.stop()


def test_subscriber_tracks_race_checkpoints_and_removal(broker, make_server, collector) -> None:
    server = make_server(
        mode=Mode.RACE,
        columns=10,
        rows=10,
        n_checkpoints=3,
        seed=7,
        tick_seconds=0.05,
        server_kwargs={"idle_timeout": 0.5},
    )
    server.start()

    store = ArenaStateStore(server.name)
    sub = ArenaSubscriber(store, broker.host, broker.port)
    col = collector(arena_state_topic(server.name))
    sub.start()
    try:
        assert sub.wait_subscribed(5.0)
        col.publish(player_request_topic(server.name, "ghost"), {"ping": True})
        snap = _wait_snapshot(
            store,
            lambda s: s.has_arena_state and s.mode == "race" and "ghost" in s.players,
        )
        assert [cp.name for cp in snap.checkpoints] == ["START", "1", "2", "3"]

        removed = _wait_snapshot(store, lambda s: "ghost" not in s.players, timeout=5.0)
        assert "ghost" not in removed.player_order
    finally:
        sub.stop()
