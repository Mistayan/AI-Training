"""Unit tests for the MQTT graphical arena viewer (arena/viewer.py)."""

from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path

import pytest

from arena.server import arena_state_topic, player_state_topic
from arena.viewer import (
    MAX_CHECKED_LEN,
    MAX_CHECKPOINT_NAME_LEN,
    MAX_INFO_LEN,
    MAX_PLAYERS,
    MAX_STATE_PAYLOAD_BYTES,
    ArenaStateStore,
    ArenaViewerApp,
    blend_hex,
    clipped_circle_polylines,
    compute_fire_ray,
    contrast_color,
    decode_state_payload,
    event_tag,
    health_color,
    player_accent_color,
    resolve_settings,
    rgb_to_hex,
)
from config import ConfigError


def _combat_arena_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "players": ["alpha", "beta"],
        "robots": [],
        "map": [
            [0, 0, 0, 0, 0],
            [0, 1, 0, 1, 0],
            [0, 0, 0, 0, 0],
            [0, 0, 0, 0, 0],
            [0, 0, 0, 0, 0],
        ],
        "checkpoints": {},
        "info": "alpha killed beta",
        "gridColumns": 5,
        "gridRows": 5,
        "pause": False,
        "mode": "combat",
        "tick": 12,
    }
    payload.update(overrides)
    return payload


def _player_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "x": 2,
        "y": 2,
        "dir": 0,
        "life": 80,
        "ammo": 90,
        "d": 0,
        "fire": False,
        "led": [10, 200, 100],
        "score": 110,
        "rank": 1,
        "nKill": 1,
        "nDeath": 0,
        "nHit": 1,
        "nFire": 3,
        "nMove": 7,
        "nCollision": 1,
        "checked": [],
        "lastChecked": "",
        "powerUps": {"shield": [1, 15, 0, "="]},
        "info": "you killed beta",
        "range": {},
    }
    payload.update(overrides)
    return payload


# ------------------------------------------------------------------ pure helpers


def test_color_and_ray_helpers() -> None:
    assert rgb_to_hex((-5, 128, 300)) == "#0080ff"
    assert contrast_color((255, 255, 255)) == "#0d1117"
    assert contrast_color((0, 0, 255)) == "#f0f6fc"

    assert health_color(80, 100) == "#3fb950"
    assert health_color(50, 100) == "#d29922"
    assert health_color(10, 100) == "#f85149"
    assert health_color(10, 0) == "#f85149"

    c1 = player_accent_color("fighter-1")
    c2 = player_accent_color("fighter-1")
    assert c1 == c2 and c1.startswith("#")

    grid = (
        (0, 0, 0, 0, 0),
        (0, 0, 1, 0, 0),
        (0, 0, 0, 0, 0),
        (0, 0, 0, 0, 0),
    )
    # Hit enemy at distance 3 facing east
    assert compute_fire_ray(1, 2, 0, 3, grid, 5, 4, fire_range=6) == (4, 2, True)
    # Wall stops shot before entering (2, 1)
    assert compute_fire_ray(0, 1, 0, 0, grid, 5, 4, fire_range=6) == (1, 1, False)
    # Border stops shot in all 4 directions
    assert compute_fire_ray(2, 2, 1, 0, grid, 5, 4, fire_range=6) == (2, 2, False)  # north blocked by wall at (2, 1)
    assert compute_fire_ray(2, 2, 2, 0, grid, 5, 4, fire_range=6) == (0, 2, False)  # west border
    assert compute_fire_ray(2, 2, 3, 0, grid, 5, 4, fire_range=6) == (2, 3, False)  # south border
    assert compute_fire_ray(2, 2, 9, 0, grid, 5, 4, fire_range=6) == (2, 2, False)  # invalid dir


def test_blend_clipped_circle_and_event_tag() -> None:
    assert blend_hex("#ffffff", "#000000", 0.0) == "#000000"
    assert blend_hex("#ffffff", "#000000", 1.0) == "#ffffff"
    assert blend_hex("#ff0000", "#0000ff", 0.5) == "#800080"
    assert blend_hex("#123456", "#abcdef", 2.0) == "#123456"

    assert clipped_circle_polylines(50.0, 50.0, 0.0, 0.0, 0.0, 100.0, 100.0) == []
    full = clipped_circle_polylines(50.0, 50.0, 20.0, 0.0, 0.0, 100.0, 100.0, steps=36)
    assert len(full) == 1
    assert len(full[0]) == 2 * 37

    clipped = clipped_circle_polylines(5.0, 5.0, 20.0, 0.0, 0.0, 100.0, 100.0, steps=72)
    assert len(clipped) >= 1
    for poly in clipped:
        assert len(poly) >= 4
        for idx in range(0, len(poly), 2):
            assert 0.0 <= poly[idx] <= 100.0
            assert 0.0 <= poly[idx + 1] <= 100.0

    assert event_tag("alpha killed beta") == "kill"
    assert event_tag("you died") == "kill"
    assert event_tag("alpha wins") == "finish"
    assert event_tag("racer finished the race") == "finish"
    assert event_tag("MQTT connected") == "conn"
    assert event_tag("arena reset") == "reset"
    assert event_tag("alpha joined") == "info"


def test_decode_state_payload() -> None:
    assert decode_state_payload(b'{"tick": 1}') == {"tick": 1}
    assert decode_state_payload(b"[1, 2]") is None
    assert decode_state_payload(b"not-json") is None
    assert decode_state_payload(b"\xff\xfe") is None
    assert decode_state_payload(b"{" * (MAX_STATE_PAYLOAD_BYTES + 1)) is None


# ------------------------------------------------------------------ state store


def test_store_combat_and_shield_snapshot() -> None:
    store = ArenaStateStore("arena1")
    store.set_connection(True, "connected")
    assert store.handle_mqtt_message(
        arena_state_topic("arena1"),
        json.dumps(_combat_arena_payload()).encode("utf-8"),
        now=10.0,
    )
    assert store.handle_mqtt_message(
        player_state_topic("arena1", "alpha"),
        json.dumps(_player_payload()).encode("utf-8"),
        now=10.5,
    )

    snap = store.snapshot()
    assert snap.connected is True
    assert snap.has_arena_state is True
    assert snap.mode == "combat"
    assert snap.tick == 12
    assert snap.columns == 5 and snap.rows == 5
    assert snap.grid[1][1] == 1
    assert snap.map_version == 1
    assert snap.player_order == ("alpha", "beta")
    p = snap.players["alpha"]
    assert p.alive is True
    assert p.shield_ticks == 15
    assert p.led == (10, 200, 100)
    assert p.n_kill == 1 and p.n_hit == 1 and p.n_fire == 3 and p.n_move == 7 and p.n_collision == 1
    assert p.from_range_only is False
    assert p.trail == ((2, 2),)


def test_store_race_inferred_mode_checkpoints_and_tick_autoincrement() -> None:
    store = ArenaStateStore("race1")
    raw = {
        "players": ["runner"],
        "map": [[0, 0, 0], [0, 0, 0], [0, 0, 0]],
        "checkpoints": {
            "2": {"x": 2, "y": 2, "i": 2},
            "START": {"x": 0, "y": 0, "i": 0},
            "1": {"x": 1, "y": 0, "i": 1},
        },
        "gridColumns": 3,
        "gridRows": 3,
    }
    assert store.apply_arena_state(raw, now=1.0)
    assert store.apply_arena_state(raw, now=2.0)
    assert store.apply_player_state(
        "runner",
        {"x": 1, "y": 0, "life": 100, "ammo": 0, "checked": ["START", "1"], "lastChecked": "1"},
        now=2.1,
    )

    snap = store.snapshot()
    assert snap.mode == "race"
    assert snap.tick == 1
    assert [cp.name for cp in snap.checkpoints] == ["START", "1", "2"]
    assert snap.players["runner"].checked == ("START", "1")
    assert snap.players["runner"].last_checked == "1"


def test_store_range_fallback_and_player_removal() -> None:
    store = ArenaStateStore("arena")
    store.apply_arena_state(_combat_arena_payload(players=["alpha", "beta"]))
    store.apply_player_state(
        "alpha",
        _player_payload(
            range={
                "beta": {"x": 4, "y": 3, "dir": 2, "life": 60, "ammo": 50, "d": 2, "fire": True, "led": [255, 0, 0]},
            },
        ),
    )

    snap = store.snapshot()
    assert snap.players["beta"].from_range_only is True
    assert snap.players["beta"].x == 4 and snap.players["beta"].y == 3
    assert snap.players["beta"].d == 0  # range d is Euclidean distance, not line-of-fire d

    # Direct message supersedes range fallback; later range reports do not overwrite direct state.
    store.apply_player_state("beta", _player_payload(x=4, y=4, life=70, score=20))
    store.apply_player_state(
        "alpha",
        _player_payload(
            range={"beta": {"x": 0, "y": 0, "dir": 1, "life": 1, "ammo": 1, "d": 5, "fire": False, "led": [0, 0, 0]}},
        ),
    )
    snap2 = store.snapshot()
    assert snap2.players["beta"].from_range_only is False
    assert (snap2.players["beta"].x, snap2.players["beta"].y) == (4, 4)
    assert snap2.players["beta"].life == 70

    # Removing beta from arena_state["players"] prunes beta and logs a leave event.
    store.apply_arena_state(_combat_arena_payload(players=["alpha"], tick=13))
    snap3 = store.snapshot()
    assert "beta" not in snap3.players
    assert snap3.player_order == ("alpha",)
    assert any(ev.text == "beta left" for ev in snap3.events)


def test_store_trails_and_reset() -> None:
    store = ArenaStateStore("arena")
    store.apply_arena_state(_combat_arena_payload(players=["alpha"], tick=1))
    store.apply_player_state("alpha", _player_payload(x=0, y=0, life=100))
    store.apply_player_state("alpha", _player_payload(x=0, y=0, life=100))  # stationary: no duplicate
    store.apply_player_state("alpha", _player_payload(x=1, y=0, life=100))
    store.apply_player_state("alpha", _player_payload(x=2, y=0, life=100))
    assert store.snapshot().players["alpha"].trail == ((0, 0), (1, 0), (2, 0))

    # Teleport (>3 Manhattan distance) resets trail
    store.apply_player_state("alpha", _player_payload(x=4, y=4, life=100))
    assert store.snapshot().players["alpha"].trail == ((4, 4),)

    # Clear trails
    store.apply_player_state("alpha", _player_payload(x=4, y=3, life=100))
    assert len(store.snapshot().players["alpha"].trail) == 2
    store.clear_trails()
    assert store.snapshot().players["alpha"].trail == ()

    # Death clears trail
    store.apply_player_state("alpha", _player_payload(x=4, y=2, life=100))
    store.apply_player_state("alpha", _player_payload(x=4, y=2, life=0))
    assert store.snapshot().players["alpha"].trail == ()
    assert store.snapshot().players["alpha"].alive is False

    # Arena reset (tick rollback & map change)
    store.apply_player_state("alpha", _player_payload(x=0, y=0, life=100))
    new_map = [[0, 0, 0, 0, 0] for _ in range(5)]
    old_map_version = store.snapshot().map_version
    store.apply_arena_state(_combat_arena_payload(players=["alpha"], tick=0, map=new_map))
    snap = store.snapshot()
    assert snap.map_version == old_map_version + 1
    assert snap.players["alpha"].trail == ()
    assert any(ev.text == "arena reset" for ev in snap.events)


def test_store_rejects_and_sanitizes_untrusted_inputs() -> None:
    with pytest.raises(ValueError):
        ArenaStateStore("bad id!")

    store = ArenaStateStore("arena")
    assert not store.handle_mqtt_message("other/topic", b'{"tick": 1}')
    assert not store.handle_mqtt_message("ludx/clients/state/arena/extra/slash", b'{"x": 1}')
    assert not store.handle_mqtt_message("ludx/clients/state/arena/bad id!", b'{"x": 1}')
    assert not store.handle_mqtt_message(arena_state_topic("arena"), b"not-json")
    assert not store.handle_mqtt_message(arena_state_topic("arena"), b'{"map": "corrupt"}')
    assert not store.handle_mqtt_message(arena_state_topic("arena"), b"{}")
    assert not store.snapshot().has_arena_state

    # Bool passed where int is expected must not be accepted as 1
    store.apply_arena_state(_combat_arena_payload(players=["alpha"], tick=True))
    store.apply_player_state(
        "alpha",
        {
            "x": True,
            "y": "oops",
            "dir": 99,
            "life": True,
            "ammo": -5,
            "led": ["r", "g", "b"],
            "fire": "yes",
        },
    )
    snap = store.snapshot()
    assert snap.tick == 0
    p = snap.players["alpha"]
    assert (p.x, p.y, p.dir) == (0, 0, 0)
    assert p.life == 0 and p.ammo == 0 and p.fire is False and p.led == (255, 255, 255)


def test_store_caps_players_info_and_checked() -> None:
    store = ArenaStateStore("bounded")
    assert store.apply_arena_state(_combat_arena_payload(players=[], info="x" * (MAX_INFO_LEN + 50), tick=1))
    assert len(store.snapshot().info) == MAX_INFO_LEN

    for i in range(MAX_PLAYERS):
        assert store.apply_player_state(
            f"p{i}",
            _player_payload(
                info="y" * (MAX_INFO_LEN + 20),
                lastChecked="z" * (MAX_CHECKPOINT_NAME_LEN + 10),
                checked=[f"c{j}" for j in range(MAX_CHECKED_LEN + 25)],
            ),
        )
    # 257th distinct player is capped out, both directly and via neighbor range.
    assert not store.apply_player_state("overflow", _player_payload())
    assert store.apply_player_state(
        "p0",
        _player_payload(range={"range-overflow": {"x": 1, "y": 1, "dir": 0, "life": 50, "ammo": 50}}),
    )

    snap = store.snapshot()
    assert len(snap.players) == MAX_PLAYERS
    assert "overflow" not in snap.players
    assert "range-overflow" not in snap.players
    assert len(snap.players["p1"].info) == MAX_INFO_LEN
    assert len(snap.players["p1"].last_checked) == MAX_CHECKPOINT_NAME_LEN
    assert len(snap.players["p1"].checked) == MAX_CHECKED_LEN


# ------------------------------------------------------------------ settings


def test_resolve_settings_precedence_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("BROKERADDRESS", "BROKERPORT", "ARENA", "USERNAME", "PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    # Windows sets USERNAME in the environment; without MQTT env vars it must be ignored.
    monkeypatch.setenv("USERNAME", "winuser")

    env_file = tmp_path / "viewer.env"
    env_file.write_text(
        "BROKERADDRESS=envfile.local\nBROKERPORT=1884\nARENA=envarena\nUSERNAME=fileuser\nPASSWORD=filepass\n",
        encoding="utf-8",
    )

    s1 = resolve_settings(env_path=env_file)
    assert (s1.host, s1.port, s1.arena, s1.username, s1.password) == (
        "envfile.local", 1884, "envarena", "fileuser", "filepass",
    )

    # Process env overrides .env when MQTT env settings are set
    monkeypatch.setenv("BROKERADDRESS", "envhost.local")
    monkeypatch.setenv("USERNAME", "envuser")
    s2 = resolve_settings(env_path=env_file, host="cli.local", port=2883)
    assert s2.host == "cli.local"
    assert s2.port == 2883
    assert s2.username == "envuser"

    # Without .env or MQTT env vars, Windows USERNAME does not leak
    monkeypatch.delenv("BROKERADDRESS")
    s3 = resolve_settings(env_path=None)
    if not (Path.cwd() / ".env").exists():
        assert s3.username is None

    with pytest.raises(ConfigError):
        resolve_settings(env_path=tmp_path / "missing.env")
    with pytest.raises(ConfigError):
        resolve_settings(env_path=env_file, port=70000)
    with pytest.raises(ConfigError):
        resolve_settings(env_path=env_file, arena="invalid arena!")
    with pytest.raises(ConfigError):
        resolve_settings(env_path=env_file, fps=0)
    with pytest.raises(ConfigError):
        resolve_settings(env_path=env_file, host="")
    with pytest.raises(ConfigError):
        resolve_settings(env_path=env_file, arena="")


# ------------------------------------------------------------------ Tk smoke test


def test_tk_viewer_smoke_renders_combat_and_race() -> None:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")

    root.withdraw()
    try:
        store = ArenaStateStore("smoke")
        app = ArenaViewerApp(root, store, host="127.0.0.1", port=1883)
        app.show_vision_var.set(True)

        # Combat frame: walls, alive shielded shooter, dead player, selected player
        store.set_connection(True, "connected")
        store.apply_arena_state(_combat_arena_payload(players=["alpha", "beta"], tick=5))
        store.apply_player_state("alpha", _player_payload(x=1, y=2, dir=0, d=3, fire=True, life=90, score=100))
        store.apply_player_state("alpha", _player_payload(x=2, y=2, dir=0, d=2, fire=True, life=90, score=100))
        store.apply_player_state("alpha", _player_payload(x=2, y=3, dir=0, d=2, fire=True, life=90, score=100))
        store.apply_player_state("beta", _player_payload(x=4, y=2, dir=2, life=0, ammo=0, score=0, info="killed"))
        app._selected_player = "alpha"
        app.render_snapshot(store.snapshot())
        root.update_idletasks()

        assert len(app.canvas.find_withtag("map")) > 0
        assert len(app.canvas.find_withtag("dynamic")) > 0
        assert set(app.tree.get_children()) == {"alpha", "beta"}
        assert app.tree.item("alpha", "tags") == ("shield",)
        assert app.tree.item("beta", "tags") == ("dead",)
        assert len(app._insp_swatch.find_all()) > 0
        assert "Laser" in app._legend_label.cget("text")
        assert "alpha killed beta" in app.events_text.get("1.0", "end")

        # Race frame: checkpoints + trails
        store.apply_arena_state(
            {
                "players": ["alpha"],
                "map": [[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]],
                "checkpoints": {"START": {"x": 0, "y": 0, "i": 0}, "1": {"x": 3, "y": 3, "i": 1}},
                "mode": "race",
                "tick": 1,
                "gridColumns": 4,
                "gridRows": 4,
            }
        )
        store.apply_player_state("alpha", _player_payload(x=1, y=0, life=100, ammo=0, checked=["START"]))
        app.render_snapshot(store.snapshot())
        root.update_idletasks()

        assert list(app.tree.get_children()) == ["alpha"]
        assert app.tree.heading("stat1", "text") == "CP"

        app.start_polling()
        assert app._after_id is not None
        app.stop_polling()
        assert app._stopped is True
        assert app._after_id is None
        app._poll()
        assert app._after_id is None
    finally:
        root.destroy()
