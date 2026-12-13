"""Integration tests of the MQTT arena server (embedded amqtt broker, raw paho clients and real pytactx Agents)."""

from __future__ import annotations

import time

import paho.mqtt.client as mqtt
import pytest

from arena.dummies import DummyBot
from arena.engine import Mode
from arena.server import (
    MAX_PAYLOAD_BYTES,
    arena_request_topic,
    arena_state_topic,
    decode_request,
    player_request_topic,
    player_state_topic,
    render_ascii,
)

pytestmark = [
    pytest.mark.integration,
    # pytactx's own client uses paho's deprecated callback API v1 (not ours to change)
    pytest.mark.filterwarnings("ignore:Callback API version 1 is deprecated:DeprecationWarning"),
]

ARENA_KEYS = {"players", "robots", "map", "checkpoints", "info", "gridColumns", "gridRows", "pause", "mode", "tick"}
PLAYER_KEYS = {
    "clientId", "playerId", "robotId", "team", "profile", "weapon", "dtCreated", "x", "y", "vx", "vy", "dir",
    "ammo", "life", "d", "range", "lastChecked", "checked", "checkedAt", "powerUps", "fire", "led", "info",
    "score", "rank", "nFire", "nHit", "nCollision", "nMove", "nKill", "nExe", "nDeath",
}  # fmt: skip


def test_broker_accepts_any_credentials(broker):
    for creds in (("u", "p"), ("other", ""), None):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"auth-{creds}")
        if creds is not None:
            client.username_pw_set(*creds)
        results = []
        client.on_connect = lambda c, u, f, rc, p, results=results: results.append(rc)
        client.connect(broker.host, broker.port)
        client.loop_start()
        deadline = time.monotonic() + 5
        while not results and time.monotonic() < deadline:
            time.sleep(0.02)
        client.disconnect()
        client.loop_stop()
        assert results and not results[0].is_failure, creds


def test_raw_client_moves_player(make_server, collector):
    server = make_server(mode=Mode.COMBAT, columns=10, rows=10)
    server.arena.add_player("p1")
    server.arena.place_player("p1", 0, 0)
    name = server.name
    col = collector(player_state_topic(name, "p1"))
    server.start()
    col.publish(player_request_topic(name, "p1"), {"x": 3, "y": 0})
    xs = []
    state = col.wait_for(player_state_topic(name, "p1"), lambda s: xs.append(s["x"]) or s["x"] == 3)
    assert set(state) == PLAYER_KEYS
    assert state["y"] == 0
    assert xs == sorted(xs) and xs[0] < 3  # progressed one tile at a time from the start


def test_arena_state_has_contract_keys(make_server, collector):
    server = make_server(mode=Mode.RACE, columns=12, rows=8, n_checkpoints=3)
    col = collector(arena_state_topic(server.name))
    server.start()
    state = col.wait_for(arena_state_topic(server.name), lambda s: True)
    assert set(state) >= ARENA_KEYS
    assert state["gridColumns"] == 12 and state["gridRows"] == 8
    assert len(state["map"]) == 8 and len(state["map"][0]) == 12
    assert set(state["checkpoints"]) == {"START", "1", "2", "3"}
    assert state["robots"] == [] and state["pause"] is False and state["mode"] == "race"


def test_invalid_payloads_do_not_stop_the_tick(make_server, collector):
    server = make_server(columns=10, rows=10)
    name = server.name
    col = collector(arena_state_topic(name), player_state_topic(name, "ok"))
    server.start()
    first = col.wait_for(arena_state_topic(name), lambda s: True)
    for payload in (b"not json", b"[1, 2, 3]", b"\xff\xfe", b"9" * 5000, b"{" * 50_000, b"x" * (100 * 1024)):
        col.publish(player_request_topic(name, "junk"), payload)
    for odd in ("bad id!", "é", "a" * 40, "..", "$x"):
        col.publish(player_request_topic(name, odd), {"x": 1})
    col.publish(player_request_topic(name, "ok"), {"x": "far", "dir": 9, "led": "red", "fire": {"a": 1}})
    col.publish(arena_request_topic(name), {"ruleArena": {"pause": True}})
    col.publish(player_request_topic(name, "ok"), {"ping": True})
    col.wait_for(player_state_topic(name, "ok"), lambda s: s["playerId"] == "ok")
    later = col.wait_for(arena_state_topic(name), lambda s: s["tick"] >= first["tick"] + 5)
    assert "junk" not in later["players"]  # never produced a valid request
    assert later["players"] == ["ok"] and later["pause"] is False


def test_flood_is_rate_limited(make_server, collector):
    server = make_server(columns=10, rows=10, server_kwargs={"max_requests_per_second": 20})
    name = server.name
    col = collector(arena_state_topic(name))
    server.start()
    start = col.wait_for(arena_state_topic(name), lambda s: True)
    for _ in range(300):
        col.client.publish(player_request_topic(name, "flood"), b'{"nExe": "src"}')
    col.wait_for(arena_state_topic(name), lambda s: s["tick"] >= start["tick"] + 10)
    with server.lock:
        n_exe = server.arena.player_state("flood")["nExe"]
    assert 1 <= n_exe <= 40  # at most 20 per one-second window got through


def test_idle_players_are_removed(make_server, collector):
    server = make_server(columns=10, rows=10, server_kwargs={"idle_timeout": 0.5})
    name = server.name
    col = collector(arena_state_topic(name))
    server.start()
    col.publish(player_request_topic(name, "ghost"), {"ping": True})
    col.wait_for(arena_state_topic(name), lambda s: "ghost" in s["players"])
    col.wait_for(arena_state_topic(name), lambda s: "ghost" not in s["players"], timeout=5)


def test_decode_and_render_helpers(make_server):
    assert decode_request(b'{"x": 1}') == {"x": 1}
    assert decode_request(b"[]") is None
    assert decode_request(b"{" * 10) is None
    assert decode_request(b'{"a": "' + b"x" * MAX_PAYLOAD_BYTES + b'"}') is None
    server = make_server(columns=5, rows=3)
    server.arena.add_player("p")
    server.arena.place_player("p", 1, 1)
    frame = render_ascii(server.arena)
    assert frame.splitlines()[2] == ".A..." and "A=p(1,1" in frame


# ---------------------------------------------------------------- real pytactx client


def _make_agent(broker, arena_name: str, player_id: str):
    from src.utils.pytactx.safe_import import import_pytactx

    Agent = import_pytactx("pytactx.agent").Agent

    return Agent(
        playerId=player_id,
        arena=arena_name,
        username="u",
        password="p",
        server=broker.host,
        port=broker.port,
        imgOutputPath=None,
        autoconnect=True,
        waitArenaConnection=True,
        verbosity=0,
        robotId="_",
        welcomePrint=False,
    )


def _update_until(agents, predicate, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for a in agents:
            a.update()
        if predicate():
            return True
    return False


def test_real_agent_moves_and_sees_dummy(broker, make_server):
    dummy = DummyBot("dummy-1", seed=1, move_chance=0.0, aggressive=False)
    server = make_server(mode=Mode.COMBAT, columns=12, rows=12, server_kwargs={"dummies": [dummy]})
    server.start()
    agent = _make_agent(broker, server.name, "bot1")
    try:
        with server.lock:
            server.arena.place_player("dummy-1", 6, 9)
            server.arena.place_player("bot1", 1, 5)
        assert _update_until([agent], lambda: (agent.x, agent.y) == (1, 5), timeout=5)
        target = (6, 4)
        assert _update_until([agent], lambda: agent.moveTowards(*target) or (agent.x, agent.y) == target)
        assert agent.game["gridColumns"] == 12 and agent.gridColumns == 12
        assert agent.life == 100
        assert _update_until([agent], lambda: "dummy-1" in agent.range, timeout=5)
        assert agent.range["dummy-1"]["x"] == 6 and agent.range["dummy-1"]["y"] == 9
        with server.lock:
            assert server.arena.player_state("bot1")["nExe"] == 1  # sources sent once, never stored
    finally:
        agent.disconnect()


def test_real_agents_fight(broker, make_server):
    server = make_server(mode=Mode.COMBAT, columns=10, rows=10)
    server.start()
    shooter = _make_agent(broker, server.name, "shooter")
    victim = _make_agent(broker, server.name, "victim")
    try:
        with server.lock:
            server.arena.place_player("shooter", 0, 0)  # free the target tiles first
            server.arena.place_player("victim", 9, 9)
            server.arena.place_player("shooter", 2, 5)
            server.arena.place_player("victim", 5, 5)
        assert _update_until([shooter, victim], lambda: (victim.x, victim.y) == (5, 5), timeout=5)
        shooter.lookAt(0)
        shooter.fire(True)
        assert _update_until([shooter, victim], lambda: victim.life < 100)
        assert shooter.nHitFire >= 1
    finally:
        shooter.disconnect()
        victim.disconnect()
