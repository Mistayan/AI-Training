"""Real-time MQTT graphical viewer for a ludx/pytactx arena.

Subscribes read-only to ``ludx/server/state/{arena}`` and ``ludx/clients/state/{arena}/+``
and renders the arena grid, walls, race checkpoints, player positions, directions, LED colours,
health/ammo bars, spawn shields, fire beams, trails, and live stats in a Tkinter window.

Run standalone against any running arena/broker::

    python -m arena.viewer
    python -m arena.viewer --host 127.0.0.1 --port 1883 --arena arena
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import math
import os
import random
import sys
import threading
import time
import zlib
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any

import paho.mqtt.client as mqtt
from dotenv import dotenv_values

from arena.engine import is_valid_id
from arena.server import arena_state_topic, player_state_topic
from config import ConfigError, base_dir
from src.utils.os_utils import utf8_console

if TYPE_CHECKING:
    import tkinter as tk

logger = logging.getLogger(__name__)

MAX_STATE_PAYLOAD_BYTES = 512 * 1024
MAX_MAP_DIM = 500
MAX_TRAIL_LEN = 60
MAX_EVENTS = 40
MAX_PLAYERS = 256
MAX_CHECKPOINTS = 1024
MAX_INFO_LEN = 256
MAX_CHECKED_LEN = 1024
MAX_CHECKPOINT_NAME_LEN = 64
_STALE_AFTER_SECONDS = 3.0

# dir -> (dx, dy): 0 EAST, 1 NORTH, 2 WEST, 3 SOUTH (y grows to the south).
_DELTAS: tuple[tuple[int, int], ...] = ((1, 0), (0, -1), (-1, 0), (0, 1))
_DIR_LABELS: tuple[str, ...] = ("E", "N", "W", "S")

_PALETTE: tuple[str, ...] = (
    "#58a6ff",
    "#f78166",
    "#3fb950",
    "#d2a8ff",
    "#ffa657",
    "#79c0ff",
    "#ff7b72",
    "#56d4dd",
    "#e3b341",
    "#a5d6ff",
)

# Dark UI palette & typography
_FONT_UI = "Segoe UI" if sys.platform == "win32" else "TkDefaultFont"
_FONT_MONO = "Consolas" if sys.platform == "win32" else "TkFixedFont"

_BG_WINDOW = "#0d1117"
_BG_SURFACE = "#161b22"
_BG_FLOOR = "#171c24"
_BG_FLOOR_ALT = "#1b212b"
_BG_GRID = "#222936"
_BG_WALL = "#2c3545"
_WALL_HI = "#4b5b75"
_WALL_SH = "#19202b"
_WALL_CORE = "#364154"
_OUTLINE_WALL = "#4f5d73"
_BORDER = "#30363d"
_TEXT = "#e6edf3"
_TEXT_MUTED = "#8b949e"
_ACCENT = "#58a6ff"


# ------------------------------------------------------------------ pure helpers


def decode_state_payload(payload: bytes) -> dict[str, Any] | None:
    """Decode an untrusted MQTT state payload; return None unless it is a JSON object <= 512 KiB."""
    if len(payload) > MAX_STATE_PAYLOAD_BYTES:
        return None
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _clamp_channel(value: int) -> int:
    return 0 if value < 0 else (255 if value > 255 else value)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    """Format an RGB tuple (clamped to ``0..255``) as ``#rrggbb``."""
    r, g, b = (_clamp_channel(int(c)) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def contrast_color(rgb: tuple[int, int, int]) -> str:
    """Return a high-contrast foreground hex colour (dark or light) for ``rgb``."""
    r, g, b = (_clamp_channel(int(c)) for c in rgb)
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return "#0d1117" if luminance > 140 else "#f0f6fc"


def health_color(life: int, max_life: int) -> str:
    """Return green/amber/red hex colour for a life bar."""
    if max_life <= 0:
        return "#f85149"
    ratio = life / max_life
    if ratio > 0.6:
        return "#3fb950"
    if ratio > 0.25:
        return "#d29922"
    return "#f85149"


def player_accent_color(player_id: str) -> str:
    """Deterministically map ``player_id`` to a vivid palette hex colour."""
    idx = zlib.crc32(player_id.encode("utf-8")) % len(_PALETTE)
    return _PALETTE[idx]


def _parse_hex(color: str) -> tuple[int, int, int]:
    text = color.lstrip("#")
    if len(text) != 6:
        raise ValueError(f"expected #rrggbb color, got {color!r}")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def blend_hex(fg_hex: str, bg_hex: str, alpha: float) -> str:
    """Linearly blend ``fg_hex`` over ``bg_hex`` with ``alpha`` clamped to ``[0.0, 1.0]``."""
    a = 0.0 if alpha < 0.0 else (1.0 if alpha > 1.0 else float(alpha))
    fr, fg, fb = _parse_hex(fg_hex)
    br, bg, bb = _parse_hex(bg_hex)
    r = round(fr * a + br * (1.0 - a))
    g = round(fg * a + bg * (1.0 - a))
    b = round(fb * a + bb * (1.0 - a))
    return rgb_to_hex((r, g, b))


def clipped_circle_polylines(
    cx: float,
    cy: float,
    radius: float,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    steps: int = 72,
) -> list[list[float]]:
    """Sample a circle and return contiguous polyline segments clipped inside ``[x0, x1] x [y0, y1]``."""
    if radius <= 0 or steps < 3:
        return []
    segments: list[list[float]] = []
    current: list[float] = []
    first_inside = False
    last_inside = False
    for i in range(steps + 1):
        theta = (2.0 * math.pi * i) / steps
        px = cx + radius * math.cos(theta)
        py = cy + radius * math.sin(theta)
        inside = x0 <= px <= x1 and y0 <= py <= y1
        if i == 0:
            first_inside = inside
        if i == steps:
            last_inside = inside
        if inside:
            current.extend((px, py))
        else:
            if len(current) >= 4:
                segments.append(current)
            current = []
    if len(current) >= 4:
        segments.append(current)
    if len(segments) >= 2 and first_inside and last_inside:
        segments[0] = segments[-1][:-2] + segments[0]
        segments.pop()
    return segments


def event_tag(text: str) -> str:
    """Classify an event message for colour-coded display in the event log."""
    low = text.lower()
    if "killed" in low or "died" in low:
        return "kill"
    if "wins" in low or "finished" in low:
        return "finish"
    if text.startswith("MQTT "):
        return "conn"
    if "reset" in low:
        return "reset"
    return "info"


def compute_fire_ray(
    x: int,
    y: int,
    direction: int,
    hit_dist: int,
    grid: tuple[tuple[int, ...], ...],
    columns: int,
    rows: int,
    fire_range: int = 6,
) -> tuple[int, int, bool]:
    """Trace a shot from ``(x, y)`` along ``direction``, stopping at walls/borders.

    Returns ``(end_x, end_y, hit_target)``.
    """
    if direction not in (0, 1, 2, 3) or columns <= 0 or rows <= 0:
        return x, y, False
    dx, dy = _DELTAS[direction]
    cx, cy = x, y
    max_steps = min(hit_dist, max(columns, rows)) if hit_dist > 0 else max(0, fire_range)
    steps = 0
    for _ in range(max_steps):
        nx, ny = cx + dx, cy + dy
        if not (0 <= nx < columns and 0 <= ny < rows):
            break
        if ny < len(grid) and nx < len(grid[ny]) and grid[ny][nx] != 0:
            break
        cx, cy = nx, ny
        steps += 1
    hit = hit_dist > 0 and steps == hit_dist
    return cx, cy, hit


def _as_int(value: Any, default: int = 0, *, minimum: int | None = None, maximum: int | None = None) -> int:
    if type(value) is not int:
        return default
    if minimum is not None and value < minimum:
        return default
    if maximum is not None and value > maximum:
        return default
    return value


def _as_bool(value: Any, default: bool = False) -> bool:
    return value if type(value) is bool else default


def _as_str(value: Any, default: str = "", *, max_len: int | None = None) -> str:
    if not isinstance(value, str):
        return default
    return value if max_len is None else value[:max_len]


def _as_led(value: Any) -> tuple[int, int, int]:
    if isinstance(value, list | tuple) and len(value) == 3 and all(type(c) is int and 0 <= c <= 255 for c in value):
        return (value[0], value[1], value[2])
    return (255, 255, 255)


def _as_shield_ticks(power_ups: Any) -> int:
    if not isinstance(power_ups, Mapping):
        return 0
    entry = power_ups.get("shield")
    if isinstance(entry, list | tuple) and len(entry) >= 2 and type(entry[1]) is int and entry[1] > 0:
        return entry[1]
    return 0


def _parse_grid(raw_map: Any) -> tuple[tuple[int, ...], ...]:
    if not isinstance(raw_map, list | tuple) or not raw_map or len(raw_map) > MAX_MAP_DIM:
        return ()
    first = raw_map[0]
    if not isinstance(first, list | tuple) or not first or len(first) > MAX_MAP_DIM:
        return ()
    width = len(first)
    rows: list[tuple[int, ...]] = []
    for raw_row in raw_map:
        if not isinstance(raw_row, list | tuple) or len(raw_row) != width:
            return ()
        if not all(type(cell) is int for cell in raw_row):
            return ()
        rows.append(tuple(1 if cell != 0 else 0 for cell in raw_row))
    return tuple(rows)


def _parse_checkpoints(raw_cps: Any) -> tuple[CheckpointSnapshot, ...]:
    if not isinstance(raw_cps, Mapping):
        return ()
    parsed: list[CheckpointSnapshot] = []
    for name, entry in raw_cps.items():
        if len(parsed) >= MAX_CHECKPOINTS:
            break
        if not isinstance(name, str) or len(name) > MAX_CHECKPOINT_NAME_LEN or not isinstance(entry, Mapping):
            continue
        x = entry.get("x")
        y = entry.get("y")
        if type(x) is not int or type(y) is not int:
            continue
        if not (0 <= x < MAX_MAP_DIM and 0 <= y < MAX_MAP_DIM):
            continue
        raw_idx = entry.get("i")
        idx = raw_idx if type(raw_idx) is int else (0 if name == "START" else 999_999)
        parsed.append(CheckpointSnapshot(name=name, x=x, y=y, index=idx))
    parsed.sort(key=lambda cp: (cp.index, cp.name))
    return tuple(parsed)


# ------------------------------------------------------------------ state store


@dataclass(frozen=True, slots=True)
class CheckpointSnapshot:
    """Immutable snapshot of a race checkpoint."""

    name: str
    x: int
    y: int
    index: int


@dataclass(frozen=True, slots=True)
class PlayerSnapshot:
    """Immutable snapshot of one player's latest known state."""

    player_id: str
    x: int
    y: int
    dir: int
    life: int
    ammo: int
    d: int
    fire: bool
    led: tuple[int, int, int]
    score: int
    rank: int
    n_kill: int
    n_death: int
    n_hit: int
    n_fire: int
    n_move: int
    n_collision: int
    checked: tuple[str, ...]
    last_checked: str
    shield_ticks: int
    info: str
    from_range_only: bool = False
    trail: tuple[tuple[int, int], ...] = ()

    @property
    def alive(self) -> bool:
        """True when the player has positive life."""
        return self.life > 0


@dataclass(frozen=True, slots=True)
class EventEntry:
    """One timestamped arena/player event for the side log."""

    tick: int
    text: str


@dataclass(frozen=True, slots=True)
class ArenaSnapshot:
    """Immutable view of the entire arena state for rendering."""

    arena_name: str
    connected: bool
    connection_status: str
    has_arena_state: bool
    tick: int
    mode: str
    paused: bool
    info: str
    columns: int
    rows: int
    grid: tuple[tuple[int, ...], ...]
    map_version: int
    checkpoints: tuple[CheckpointSnapshot, ...]
    player_order: tuple[str, ...]
    players: dict[str, PlayerSnapshot]
    max_life: int
    max_ammo: int
    events: tuple[EventEntry, ...]
    last_message_monotonic: float | None
    revision: int


class ArenaStateStore:
    """Thread-safe aggregator of MQTT ``arena_state`` and ``player_state`` messages."""

    def __init__(self, arena_name: str) -> None:
        if not is_valid_id(arena_name):
            raise ValueError(f"invalid arena name {arena_name!r}")
        self.arena_name = arena_name
        self._lock = threading.Lock()
        self._connected = False
        self._connection_status = "disconnected"
        self._has_arena_state = False
        self._tick = 0
        self._mode = "combat"
        self._paused = False
        self._info = ""
        self._columns = 30
        self._rows = 30
        self._grid: tuple[tuple[int, ...], ...] = ()
        self._map_version = 0
        self._checkpoints: tuple[CheckpointSnapshot, ...] = ()
        self._player_order: list[str] = []
        self._players: dict[str, PlayerSnapshot] = {}
        self._direct_players: set[str] = set()
        self._trails: dict[str, deque[tuple[int, int]]] = {}
        self._max_life = 100
        self._max_ammo = 100
        self._events: deque[EventEntry] = deque(maxlen=MAX_EVENTS)
        self._last_message_monotonic: float | None = None
        self._revision = 0

    @property
    def revision(self) -> int:
        """Monotonic counter incremented on every state or connection change."""
        with self._lock:
            return self._revision

    def _append_event(self, tick: int, text: str) -> None:
        if not text:
            return
        if self._events and self._events[-1].tick == tick and self._events[-1].text == text:
            return
        self._events.append(EventEntry(tick=tick, text=text))

    def set_connection(self, connected: bool, status: str) -> None:
        """Record MQTT connection state changes."""
        with self._lock:
            prev_connected = self._connected
            prev_status = self._connection_status
            self._connected = connected
            self._connection_status = status
            if (
                (connected != prev_connected or (status != prev_status and status in ("connected", "disconnected")))
                and (connected or prev_connected or status.startswith("refused"))
            ):
                self._append_event(self._tick, f"MQTT {status}")
            self._revision += 1

    def clear_trails(self) -> None:
        """Clear all recorded movement trails."""
        with self._lock:
            self._trails.clear()
            for pid, snap in list(self._players.items()):
                if snap.trail:
                    self._players[pid] = replace(snap, trail=())
            self._revision += 1

    def apply_arena_state(self, payload: Mapping[str, Any], *, now: float | None = None) -> bool:
        """Merge a decoded ``ludx/server/state/{arena}`` payload."""
        if not isinstance(payload, Mapping):
            return False
        with self._lock:
            parsed_grid = _parse_grid(payload.get("map"))
            if "map" in payload and not parsed_grid and not self._has_arena_state:
                return False
            if not self._has_arena_state and not parsed_grid and not any(
                k in payload for k in ("gridColumns", "gridRows", "players", "tick", "checkpoints")
            ):
                return False
            if parsed_grid:
                rows = len(parsed_grid)
                cols = len(parsed_grid[0])
                new_grid = parsed_grid
            else:
                cols = _as_int(payload.get("gridColumns"), self._columns, minimum=1, maximum=MAX_MAP_DIM)
                rows = _as_int(payload.get("gridRows"), self._rows, minimum=1, maximum=MAX_MAP_DIM)
                if self._grid and len(self._grid) == rows and len(self._grid[0]) == cols:
                    new_grid = self._grid
                else:
                    new_grid = tuple((0,) * cols for _ in range(rows))

            if "checkpoints" in payload and isinstance(payload["checkpoints"], Mapping):
                checkpoints = _parse_checkpoints(payload["checkpoints"])
            else:
                checkpoints = self._checkpoints if self._has_arena_state else ()

            raw_mode = payload.get("mode")
            if raw_mode in ("race", "combat"):
                mode = raw_mode
            elif checkpoints:
                mode = "race"
            elif self._has_arena_state:
                mode = self._mode
            else:
                mode = "combat"

            raw_tick = payload.get("tick")
            if type(raw_tick) is int and raw_tick >= 0:
                tick = raw_tick
            else:
                tick = (self._tick + 1) if self._has_arena_state else 0

            paused = _as_bool(payload.get("pause"), self._paused if self._has_arena_state else False)
            info = _as_str(payload.get("info"), "", max_len=MAX_INFO_LEN) if "info" in payload else self._info

            grid_changed = new_grid != self._grid or cols != self._columns or rows != self._rows
            tick_rolled_back = self._has_arena_state and tick < self._tick
            if grid_changed:
                self._map_version += 1
            if self._has_arena_state and (grid_changed or tick_rolled_back):
                self._trails.clear()
                self._max_life = 100
                self._max_ammo = 100
                for pid, snap in list(self._players.items()):
                    if snap.trail:
                        self._players[pid] = replace(snap, trail=())
                self._append_event(tick, "arena reset")

            raw_players = payload.get("players")
            if isinstance(raw_players, list | tuple):
                seen_ids: set[str] = set()
                new_order: list[str] = []
                for item in raw_players:
                    if is_valid_id(item) and item not in seen_ids:
                        seen_ids.add(item)
                        new_order.append(item)
                        if len(new_order) >= MAX_PLAYERS:
                            break
                old_set = set(self._player_order)
                for pid in new_order:
                    if pid not in old_set:
                        self._append_event(tick, f"{pid} joined")
                for pid in self._player_order:
                    if pid not in seen_ids:
                        self._append_event(tick, f"{pid} left")
                for removed_id in (set(self._players) | set(self._trails) | self._direct_players) - seen_ids:
                    self._players.pop(removed_id, None)
                    self._direct_players.discard(removed_id)
                    self._trails.pop(removed_id, None)
                self._player_order = new_order

            if info and info != self._info:
                self._append_event(tick, info)

            self._has_arena_state = True
            self._tick = tick
            self._mode = mode
            self._paused = paused
            self._info = info
            self._columns = cols
            self._rows = rows
            self._grid = new_grid
            self._checkpoints = checkpoints
            self._last_message_monotonic = time.monotonic() if now is None else now
            self._revision += 1
            return True

    def _update_trail(
        self, pid: str, x: int, y: int, life: int, prev: PlayerSnapshot | None,
    ) -> tuple[tuple[int, int], ...]:
        if life <= 0:
            self._trails.pop(pid, None)
            return ()
        trail = self._trails.get(pid)
        teleported = prev is not None and (not prev.alive or abs(x - prev.x) + abs(y - prev.y) > 3)
        if trail is None or teleported:
            trail = deque([(x, y)], maxlen=MAX_TRAIL_LEN)
            self._trails[pid] = trail
        elif not trail or trail[-1] != (x, y):
            trail.append((x, y))
        return tuple(trail)

    def apply_player_state(self, player_id: str, payload: Mapping[str, Any], *, now: float | None = None) -> bool:
        """Merge a decoded ``ludx/clients/state/{arena}/{player_id}`` payload."""
        if not is_valid_id(player_id) or not isinstance(payload, Mapping):
            return False
        with self._lock:
            prev = self._players.get(player_id)
            if prev is None and len(self._players) >= MAX_PLAYERS:
                return False
            x = _as_int(payload.get("x"), prev.x if prev else 0, minimum=0, maximum=MAX_MAP_DIM)
            y = _as_int(payload.get("y"), prev.y if prev else 0, minimum=0, maximum=MAX_MAP_DIM)
            direction = _as_int(payload.get("dir"), prev.dir if prev else 0, minimum=0, maximum=3)
            life = _as_int(payload.get("life"), 0, minimum=0)
            ammo = _as_int(payload.get("ammo"), 0, minimum=0)
            d = _as_int(payload.get("d"), 0, minimum=0, maximum=MAX_MAP_DIM)
            fire = _as_bool(payload.get("fire"), False)
            led = _as_led(payload.get("led"))
            score = _as_int(payload.get("score"), 0)
            rank = _as_int(payload.get("rank"), 0, minimum=0)
            n_kill = _as_int(payload.get("nKill"), 0, minimum=0)
            n_death = _as_int(payload.get("nDeath"), 0, minimum=0)
            n_hit = _as_int(payload.get("nHit"), 0, minimum=0)
            n_fire = _as_int(payload.get("nFire"), 0, minimum=0)
            n_move = _as_int(payload.get("nMove"), 0, minimum=0)
            n_collision = _as_int(payload.get("nCollision"), 0, minimum=0)
            raw_checked = payload.get("checked")
            checked = (
                tuple(
                    islice(
                        (c[:MAX_CHECKPOINT_NAME_LEN] for c in raw_checked if isinstance(c, str)),
                        MAX_CHECKED_LEN,
                    )
                )
                if isinstance(raw_checked, list | tuple)
                else ()
            )
            last_checked = _as_str(payload.get("lastChecked"), "", max_len=MAX_CHECKPOINT_NAME_LEN)
            shield_ticks = _as_shield_ticks(payload.get("powerUps"))
            info = _as_str(payload.get("info"), "", max_len=MAX_INFO_LEN)

            self._max_life = max(self._max_life, life)
            self._max_ammo = max(self._max_ammo, ammo)
            trail = self._update_trail(player_id, x, y, life, prev)

            if player_id not in self._player_order:
                self._player_order.append(player_id)
                self._append_event(self._tick, f"{player_id} joined")

            self._direct_players.add(player_id)
            self._players[player_id] = PlayerSnapshot(
                player_id=player_id,
                x=x,
                y=y,
                dir=direction,
                life=life,
                ammo=ammo,
                d=d,
                fire=fire,
                led=led,
                score=score,
                rank=rank,
                n_kill=n_kill,
                n_death=n_death,
                n_hit=n_hit,
                n_fire=n_fire,
                n_move=n_move,
                n_collision=n_collision,
                checked=checked,
                last_checked=last_checked,
                shield_ticks=shield_ticks,
                info=info,
                from_range_only=False,
                trail=trail,
            )

            raw_range = payload.get("range")
            if isinstance(raw_range, Mapping):
                for other_id, entry in raw_range.items():
                    if (
                        not is_valid_id(other_id)
                        or other_id == player_id
                        or other_id in self._direct_players
                        or not isinstance(entry, Mapping)
                    ):
                        continue
                    if self._has_arena_state and self._player_order and other_id not in self._player_order:
                        continue
                    other_prev = self._players.get(other_id)
                    if other_prev is None and len(self._players) >= MAX_PLAYERS:
                        continue
                    ox = _as_int(entry.get("x"), other_prev.x if other_prev else 0, minimum=0, maximum=MAX_MAP_DIM)
                    oy = _as_int(entry.get("y"), other_prev.y if other_prev else 0, minimum=0, maximum=MAX_MAP_DIM)
                    odir = _as_int(entry.get("dir"), other_prev.dir if other_prev else 0, minimum=0, maximum=3)
                    olife = _as_int(entry.get("life"), 0, minimum=0)
                    oammo = _as_int(entry.get("ammo"), 0, minimum=0)
                    ofire = _as_bool(entry.get("fire"), False)
                    oled = _as_led(entry.get("led"))
                    self._max_life = max(self._max_life, olife)
                    self._max_ammo = max(self._max_ammo, oammo)
                    otrail = self._update_trail(other_id, ox, oy, olife, other_prev)
                    if other_id not in self._player_order:
                        self._player_order.append(other_id)
                    self._players[other_id] = PlayerSnapshot(
                        player_id=other_id,
                        x=ox,
                        y=oy,
                        dir=odir,
                        life=olife,
                        ammo=oammo,
                        d=0,
                        fire=ofire,
                        led=oled,
                        score=other_prev.score if other_prev else 0,
                        rank=other_prev.rank if other_prev else 0,
                        n_kill=other_prev.n_kill if other_prev else 0,
                        n_death=other_prev.n_death if other_prev else 0,
                        n_hit=other_prev.n_hit if other_prev else 0,
                        n_fire=other_prev.n_fire if other_prev else 0,
                        n_move=other_prev.n_move if other_prev else 0,
                        n_collision=other_prev.n_collision if other_prev else 0,
                        checked=other_prev.checked if other_prev else (),
                        last_checked=other_prev.last_checked if other_prev else "",
                        shield_ticks=0,
                        info=other_prev.info if other_prev else "",
                        from_range_only=True,
                        trail=otrail,
                    )

            self._last_message_monotonic = time.monotonic() if now is None else now
            self._revision += 1
            return True

    def handle_mqtt_message(self, topic: str, payload: bytes, *, now: float | None = None) -> bool:
        """Dispatch an incoming MQTT topic/payload pair to the store."""
        if topic == arena_state_topic(self.arena_name):
            data = decode_state_payload(payload)
            if data is None:
                return False
            return self.apply_arena_state(data, now=now)
        prefix = f"ludx/clients/state/{self.arena_name}/"
        if topic.startswith(prefix):
            player_id = topic[len(prefix) :]
            if "/" in player_id or not is_valid_id(player_id):
                return False
            data = decode_state_payload(payload)
            if data is None:
                return False
            return self.apply_player_state(player_id, data, now=now)
        return False

    def snapshot(self) -> ArenaSnapshot:
        """Return a consistent immutable snapshot of the current arena state."""
        with self._lock:
            return ArenaSnapshot(
                arena_name=self.arena_name,
                connected=self._connected,
                connection_status=self._connection_status,
                has_arena_state=self._has_arena_state,
                tick=self._tick,
                mode=self._mode,
                paused=self._paused,
                info=self._info,
                columns=self._columns,
                rows=self._rows,
                grid=self._grid,
                map_version=self._map_version,
                checkpoints=self._checkpoints,
                player_order=tuple(self._player_order),
                players=dict(self._players),
                max_life=self._max_life,
                max_ammo=self._max_ammo,
                events=tuple(self._events),
                last_message_monotonic=self._last_message_monotonic,
                revision=self._revision,
            )


# ------------------------------------------------------------------ MQTT subscriber


class ArenaSubscriber:
    """Read-only paho-mqtt subscriber feeding an :class:`ArenaStateStore`."""

    def __init__(
        self,
        store: ArenaStateStore,
        host: str = "127.0.0.1",
        port: int = 1883,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        self.store = store
        self.host = host
        self.port = port
        self.client_id = f"viewer-{store.arena_name}-{random.randrange(16**8):08x}"
        self._stopping = threading.Event()
        self._subscribed = threading.Event()
        self._started = False
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id)
        if username is not None:
            self._client.username_pw_set(username, password)
        self._client.reconnect_delay_set(min_delay=1, max_delay=10)
        self._client.on_connect = self._on_connect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    def start(self) -> None:
        """Connect asynchronously to the broker and start paho's network thread."""
        if self._started:
            return
        self._stopping.clear()
        self._subscribed.clear()
        self.store.set_connection(False, "connecting")
        self._client.connect_async(self.host, self.port, keepalive=30)
        self._client.loop_start()
        self._started = True
        logger.info("viewer subscribing to arena %s on %s:%s", self.store.arena_name, self.host, self.port)

    def wait_subscribed(self, timeout: float = 5.0) -> bool:
        """Block until MQTT subscriptions are acknowledged (mainly for tests)."""
        return self._subscribed.wait(timeout)

    def stop(self) -> None:
        """Disconnect and stop the MQTT network loop (idempotent)."""
        self._stopping.set()
        if not self._started:
            return
        with contextlib.suppress(Exception):
            self._client.disconnect()
        with contextlib.suppress(Exception):
            self._client.loop_stop()
        self._started = False
        self.store.set_connection(False, "disconnected")

    def __enter__(self) -> ArenaSubscriber:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any) -> None:
        if reason_code.is_failure:
            logger.warning("viewer connection refused: %s", reason_code)
            self.store.set_connection(False, f"refused: {reason_code}")
            return
        topics = [
            (arena_state_topic(self.store.arena_name), 0),
            (player_state_topic(self.store.arena_name, "+"), 0),
        ]
        client.subscribe(topics)
        self.store.set_connection(True, "connected")

    def _on_subscribe(self, client: mqtt.Client, userdata: Any, mid: int, reason_codes: Any, properties: Any) -> None:
        if any(rc.is_failure for rc in reason_codes):
            logger.error("viewer subscription refused: %s", reason_codes)
            self.store.set_connection(False, "subscribe refused")
            return
        self._subscribed.set()

    def _on_disconnect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any) -> None:
        self._subscribed.clear()
        if not self._stopping.is_set():
            logger.warning("viewer disconnected from broker (%s), reconnecting", reason_code)
            self.store.set_connection(False, "disconnected")

    def _on_message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage) -> None:
        try:
            self.store.handle_mqtt_message(message.topic, message.payload)
        except Exception:
            logger.exception("error handling viewer MQTT message on %s", message.topic[:120])


# ------------------------------------------------------------------ Tkinter GUI


def _import_tk() -> tuple[Any, Any]:
    try:
        import tkinter as tk
        from tkinter import ttk
    except ImportError as exc:
        raise RuntimeError(f"tkinter is not available: {exc}") from exc

    return tk, ttk


class ArenaViewerApp:
    """Tkinter real-time viewer window rendering snapshots from :class:`ArenaStateStore`."""

    def __init__(
        self,
        root: tk.Tk,
        store: ArenaStateStore,
        *,
        host: str = "127.0.0.1",
        port: int = 1883,
        fps: int = 20,
        fire_range: int = 6,
        view_range: float = 8.0,
        show_trails: bool = True,
    ) -> None:
        tk, ttk = _import_tk()
        self._tk = tk
        self._ttk = ttk
        self.root = root
        self.store = store
        self.host = host
        self.port = port
        self.fps = max(1, min(60, fps))
        self.fire_range = max(0, fire_range)
        self.view_range = max(0.0, view_range)

        self._poll_interval_ms = max(16, int(1000 / self.fps))
        self._last_revision = -1
        self._last_stale_check = 0.0
        self._rendered_map_key: tuple[int, int, int, int, int] | None = None
        self._last_mode_rendered: str | None = None
        self._last_events_rendered: tuple[EventEntry, ...] = ()
        self._selected_player: str | None = None
        self._syncing_tree = False
        self._layout: tuple[float, float, float, int, int] = (16.0, 16.0, 20.0, 30, 30)
        self._last_snapshot: ArenaSnapshot = store.snapshot()
        self._after_id: str | None = None
        self._stopped = False

        self.show_trails_var = tk.BooleanVar(value=show_trails)
        self.show_labels_var = tk.BooleanVar(value=True)
        self.show_vision_var = tk.BooleanVar(value=False)

        self.root.title(f"Arena Viewer - {store.arena_name} ({host}:{port})")
        self.root.configure(bg=_BG_WINDOW)
        self.root.geometry("1100x740")
        self.root.minsize(760, 520)

        self._configure_styles()
        self._build_ui()
        self.render_snapshot(self._last_snapshot)

    def _configure_styles(self) -> None:
        style = self._ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure(
            "Arena.Treeview",
            background=_BG_WINDOW,
            fieldbackground=_BG_WINDOW,
            foreground=_TEXT,
            borderwidth=0,
            rowheight=24,
            font=(_FONT_UI, 9),
        )
        style.map(
            "Arena.Treeview",
            background=[("selected", "#1f4f82")],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Arena.Treeview.Heading",
            background=_BG_SURFACE,
            foreground=_TEXT_MUTED,
            relief="flat",
            borderwidth=0,
            font=(_FONT_UI, 8, "bold"),
        )
        style.map("Arena.Treeview.Heading", background=[("active", "#21262d")])

    def _build_ui(self) -> None:
        tk, ttk = self._tk, self._ttk

        # Top status bar
        top = tk.Frame(self.root, bg=_BG_SURFACE, height=42, highlightbackground=_BORDER, highlightthickness=1)
        top.pack(side="top", fill="x")
        top.pack_propagate(False)

        self._conn_dot = tk.Label(top, text="●", bg=_BG_SURFACE, fg="#f85149", font=(_FONT_UI, 11))
        self._conn_dot.pack(side="left", padx=(10, 4))

        self._conn_label = tk.Label(
            top,
            text=f"Disconnected  {self.host}:{self.port} / {self.store.arena_name}",
            bg=_BG_SURFACE,
            fg=_TEXT,
            font=(_FONT_UI, 9, "bold"),
        )
        self._conn_label.pack(side="left", padx=(0, 12))

        self._mode_label = tk.Label(
            top, text="COMBAT", bg="#da3633", fg="#ffffff", padx=8, pady=2, font=(_FONT_UI, 8, "bold"),
        )
        self._mode_label.pack(side="left", padx=(0, 8))

        self._tick_label = tk.Label(
            top, text="Tick 0", bg=_BG_SURFACE, fg=_TEXT, font=(_FONT_MONO, 9, "bold"),
        )
        self._tick_label.pack(side="left", padx=(0, 8))

        self._state_badge = tk.Label(
            top, text="WAITING", bg="#30363d", fg=_TEXT_MUTED, padx=6, pady=2, font=(_FONT_UI, 8, "bold"),
        )
        self._state_badge.pack(side="left", padx=(0, 10))

        self._info_label = tk.Label(
            top, text="", bg=_BG_SURFACE, fg="#79c0ff", anchor="w", font=(_FONT_UI, 9),
        )
        self._info_label.pack(side="left", fill="x", expand=True, padx=(0, 8))

        controls = tk.Frame(top, bg=_BG_SURFACE)
        controls.pack(side="right", padx=8)

        for label, var in (
            ("Trails", self.show_trails_var),
            ("Labels", self.show_labels_var),
            ("Vision", self.show_vision_var),
        ):
            cb = tk.Checkbutton(
                controls,
                text=label,
                variable=var,
                command=self._on_toggle_change,
                bg=_BG_SURFACE,
                fg=_TEXT,
                selectcolor="#1f6feb",
                activebackground=_BG_SURFACE,
                activeforeground=_TEXT,
                highlightthickness=0,
                font=(_FONT_UI, 9),
            )
            cb.pack(side="left", padx=4)

        clear_btn = tk.Button(
            controls,
            text="Clear",
            command=self._on_clear_trails,
            bg="#21262d",
            fg=_TEXT,
            activebackground="#30363d",
            activeforeground=_TEXT,
            relief="flat",
            padx=8,
            pady=2,
            font=(_FONT_UI, 8),
        )
        clear_btn.pack(side="left", padx=(6, 0))

        # Main workspace
        body = tk.Frame(self.root, bg=_BG_WINDOW)
        body.pack(side="top", fill="both", expand=True)

        left = tk.Frame(body, bg=_BG_WINDOW)
        left.pack(side="left", fill="both", expand=True)

        legend_bar = tk.Frame(left, bg=_BG_SURFACE, height=24, highlightbackground=_BORDER, highlightthickness=1)
        legend_bar.pack(side="bottom", fill="x")
        legend_bar.pack_propagate(False)
        self._legend_label = tk.Label(
            legend_bar,
            text="",
            bg=_BG_SURFACE,
            fg=_TEXT_MUTED,
            anchor="w",
            padx=10,
            font=(_FONT_UI, 8),
        )
        self._legend_label.pack(side="left", fill="x", expand=True)

        self.canvas = tk.Canvas(left, bg=_BG_WINDOW, highlightthickness=0)
        self.canvas.pack(side="top", fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Button-1>", self._on_canvas_click)

        side = tk.Frame(body, bg=_BG_SURFACE, width=352, highlightbackground=_BORDER, highlightthickness=1)
        side.pack(side="right", fill="y")
        side.pack_propagate(False)

        # Players table
        players_hdr = tk.Label(
            side, text="PLAYERS", bg=_BG_SURFACE, fg=_TEXT_MUTED, anchor="w", font=(_FONT_UI, 8, "bold"),
        )
        players_hdr.pack(side="top", fill="x", padx=10, pady=(10, 4))

        tree_wrap = tk.Frame(side, bg=_BG_WINDOW, highlightbackground=_BORDER, highlightthickness=1)
        tree_wrap.pack(side="top", fill="both", expand=True, padx=10)

        self.tree = ttk.Treeview(
            tree_wrap,
            columns=("rank", "player", "stat1", "stat2", "score"),
            show="headings",
            selectmode="browse",
            style="Arena.Treeview",
            height=9,
        )
        self.tree.column("rank", width=30, anchor="center", stretch=False)
        self.tree.column("player", width=108, anchor="w", stretch=True)
        self.tree.column("stat1", width=60, anchor="center", stretch=False)
        self.tree.column("stat2", width=52, anchor="center", stretch=False)
        self.tree.column("score", width=54, anchor="e", stretch=False)
        self.tree.tag_configure("alive", foreground=_TEXT)
        self.tree.tag_configure("shield", foreground="#56d4dd")
        self.tree.tag_configure("dead", foreground="#6e7681")
        self._apply_tree_headings("combat")
        self.tree.pack(side="left", fill="both", expand=True)

        tree_scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        # Inspector card
        insp_hdr = tk.Label(
            side, text="INSPECTOR", bg=_BG_SURFACE, fg=_TEXT_MUTED, anchor="w", font=(_FONT_UI, 8, "bold"),
        )
        insp_hdr.pack(side="top", fill="x", padx=10, pady=(10, 4))

        insp = tk.Frame(side, bg=_BG_WINDOW, highlightbackground=_BORDER, highlightthickness=1, padx=10, pady=8)
        insp.pack(side="top", fill="x", padx=10)

        insp_top = tk.Frame(insp, bg=_BG_WINDOW)
        insp_top.pack(side="top", fill="x")
        self._insp_swatch = tk.Canvas(insp_top, width=16, height=16, bg=_BG_WINDOW, highlightthickness=0)
        self._insp_swatch.pack(side="left", padx=(0, 6))
        self._insp_title = tk.Label(
            insp_top,
            text="No player selected",
            bg=_BG_WINDOW,
            fg=_TEXT,
            anchor="w",
            font=(_FONT_UI, 10, "bold"),
        )
        self._insp_title.pack(side="left", fill="x", expand=True)
        self._insp_status = tk.Label(
            insp_top, text="", bg=_BG_WINDOW, fg=_TEXT_MUTED, anchor="e", font=(_FONT_UI, 8, "bold"),
        )
        self._insp_status.pack(side="right")

        self._insp_pos = tk.Label(
            insp,
            text="Click a player on the grid or list",
            bg=_BG_WINDOW,
            fg=_TEXT_MUTED,
            anchor="w",
            font=(_FONT_MONO, 8),
        )
        self._insp_pos.pack(side="top", fill="x", pady=(2, 6))

        hp_row = tk.Frame(insp, bg=_BG_WINDOW)
        hp_row.pack(side="top", fill="x", pady=2)
        tk.Label(hp_row, text="HP", bg=_BG_WINDOW, fg=_TEXT_MUTED, width=5, anchor="w", font=(_FONT_UI, 8)).pack(
            side="left",
        )
        self._hp_bar = tk.Canvas(
            hp_row, bg="#21262d", height=12, highlightthickness=1, highlightbackground=_BORDER,
        )
        self._hp_bar.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self._hp_val = tk.Label(
            hp_row, text="-", bg=_BG_WINDOW, fg=_TEXT, width=8, anchor="e", font=(_FONT_MONO, 8),
        )
        self._hp_val.pack(side="right")

        ammo_row = tk.Frame(insp, bg=_BG_WINDOW)
        ammo_row.pack(side="top", fill="x", pady=2)
        tk.Label(
            ammo_row, text="Ammo", bg=_BG_WINDOW, fg=_TEXT_MUTED, width=5, anchor="w", font=(_FONT_UI, 8),
        ).pack(side="left")
        self._ammo_bar = tk.Canvas(
            ammo_row, bg="#21262d", height=12, highlightthickness=1, highlightbackground=_BORDER,
        )
        self._ammo_bar.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self._ammo_val = tk.Label(
            ammo_row, text="-", bg=_BG_WINDOW, fg=_TEXT, width=8, anchor="e", font=(_FONT_MONO, 8),
        )
        self._ammo_val.pack(side="right")

        self._insp_stats = tk.Label(
            insp, text="", bg=_BG_WINDOW, fg=_TEXT, anchor="w", justify="left", font=(_FONT_MONO, 8),
        )
        self._insp_stats.pack(side="top", fill="x", pady=(6, 0))

        self._insp_extra = tk.Label(
            insp,
            text="",
            bg=_BG_WINDOW,
            fg="#79c0ff",
            anchor="w",
            justify="left",
            wraplength=308,
            font=(_FONT_UI, 8),
        )
        self._insp_extra.pack(side="top", fill="x", pady=(2, 0))

        # Event log
        ev_hdr = tk.Label(
            side, text="EVENTS", bg=_BG_SURFACE, fg=_TEXT_MUTED, anchor="w", font=(_FONT_UI, 8, "bold"),
        )
        ev_hdr.pack(side="top", fill="x", padx=10, pady=(10, 4))

        ev_wrap = tk.Frame(side, bg=_BG_WINDOW, highlightbackground=_BORDER, highlightthickness=1)
        ev_wrap.pack(side="top", fill="both", expand=False, padx=10, pady=(0, 10))
        self.events_text = tk.Text(
            ev_wrap,
            bg=_BG_WINDOW,
            fg="#c9d1d9",
            height=8,
            wrap="word",
            relief="flat",
            borderwidth=0,
            padx=6,
            pady=4,
            font=(_FONT_MONO, 8),
            state="disabled",
        )
        self.events_text.tag_configure("ts", foreground="#6e7681")
        self.events_text.tag_configure("kill", foreground="#ff7b72")
        self.events_text.tag_configure("finish", foreground="#3fb950")
        self.events_text.tag_configure("conn", foreground="#58a6ff")
        self.events_text.tag_configure("reset", foreground="#e3b341")
        self.events_text.tag_configure("info", foreground="#c9d1d9")
        self.events_text.pack(side="left", fill="both", expand=True)

    # ------------------------------------------------------------------ polling & callbacks

    def start_polling(self) -> None:
        """Start periodic UI refreshes from :attr:`store`."""
        self._stopped = False
        self._poll()

    def stop_polling(self) -> None:
        """Cancel any scheduled UI refresh callback."""
        self._stopped = True
        if self._after_id is not None:
            with contextlib.suppress(Exception):
                self.root.after_cancel(self._after_id)
            self._after_id = None

    def _poll(self) -> None:
        if self._stopped:
            return
        rev = self.store.revision
        now = time.monotonic()
        if rev != self._last_revision or (now - self._last_stale_check) >= 1.0:
            self._last_revision = rev
            self._last_stale_check = now
            self.render_snapshot(self.store.snapshot())
        if not self._stopped:
            self._after_id = self.root.after(self._poll_interval_ms, self._poll)

    def _on_canvas_configure(self, _event: Any) -> None:
        self.render_snapshot(self._last_snapshot)

    def _on_toggle_change(self) -> None:
        self._draw_dynamic(self._last_snapshot)

    def _on_clear_trails(self) -> None:
        self.store.clear_trails()
        self.render_snapshot(self.store.snapshot())

    def _on_tree_select(self, _event: Any) -> None:
        if self._syncing_tree:
            return
        sel = self.tree.selection()
        self._selected_player = sel[0] if sel else None
        self._draw_dynamic(self._last_snapshot)
        self._update_inspector(self._last_snapshot)

    def _on_canvas_click(self, event: Any) -> None:
        snap = self._last_snapshot
        if not snap.players:
            return
        ox, oy, cell_size, _, _ = self._layout
        threshold = max(cell_size * 0.75, 16.0)
        best_pid: str | None = None
        best_dist = float("inf")
        for pid, p in snap.players.items():
            px = ox + (p.x + 0.5) * cell_size
            py = oy + (p.y + 0.5) * cell_size
            dist = math.hypot(event.x - px, event.y - py)
            if dist <= threshold and dist < best_dist:
                best_dist = dist
                best_pid = pid
        if best_pid != self._selected_player:
            self._selected_player = best_pid
            self._sync_tree_selection(snap)
            self._draw_dynamic(snap)
            self._update_inspector(snap)

    # ------------------------------------------------------------------ rendering

    def render_snapshot(self, snap: ArenaSnapshot) -> None:
        """Render ``snap`` onto the header, canvas, player list, inspector, and event log."""
        self._last_snapshot = snap
        if self._selected_player is not None and self._selected_player not in snap.players:
            self._selected_player = None

        self._update_header(snap)
        self._compute_layout(snap)
        self._ensure_static_map(snap)
        self._draw_dynamic(snap)
        self._update_tree(snap)
        self._update_inspector(snap)
        self._update_events(snap)

    def _update_header(self, snap: ArenaSnapshot) -> None:
        if snap.connected:
            self._conn_dot.configure(fg="#3fb950")
            self._conn_label.configure(text=f"Connected  {self.host}:{self.port} / {snap.arena_name}")
        elif snap.connection_status == "connecting":
            self._conn_dot.configure(fg="#d29922")
            self._conn_label.configure(text=f"Connecting...  {self.host}:{self.port} / {snap.arena_name}")
        else:
            self._conn_dot.configure(fg="#f85149")
            self._conn_label.configure(
                text=f"{snap.connection_status.capitalize()}  {self.host}:{self.port} / {snap.arena_name}",
            )

        if snap.mode == "race":
            self._mode_label.configure(text="RACE", bg="#1f6feb")
            self._legend_label.configure(
                text="■ Wall   ◆ S = Start   ■ Checked   ■ Pending   ● Bot + Trail   [Click bot to inspect]",
            )
        else:
            self._mode_label.configure(text="COMBAT", bg="#da3633")
            self._legend_label.configure(
                text="■ Wall   ● Fill = Bot LED / Rim = ID   ▬ Laser   ◌ Shield   ✕ Dead   [Click bot to inspect]",
            )

        self._tick_label.configure(text=f"Tick {snap.tick}")

        age = None if snap.last_message_monotonic is None else (time.monotonic() - snap.last_message_monotonic)
        if not snap.has_arena_state:
            self._state_badge.configure(text="WAITING", bg="#30363d", fg=_TEXT_MUTED)
        elif snap.paused:
            self._state_badge.configure(text="PAUSED", bg="#9e6a03", fg="#ffffff")
        elif age is not None and age >= _STALE_AFTER_SECONDS:
            self._state_badge.configure(text=f"SILENT {int(age)}s", bg="#6e3630", fg="#ffdcd7")
        else:
            self._state_badge.configure(text="LIVE", bg="#238636", fg="#ffffff")

        info_text = snap.info if len(snap.info) <= 72 else f"{snap.info[:69]}..."
        self._info_label.configure(text=info_text)

    def _canvas_size(self) -> tuple[int, int]:
        w = int(self.canvas.winfo_width())
        h = int(self.canvas.winfo_height())
        if w < 20:
            w = max(400, int(self.canvas.winfo_reqwidth()))
        if h < 20:
            h = max(400, int(self.canvas.winfo_reqheight()))
        return w, h

    def _compute_layout(self, snap: ArenaSnapshot) -> None:
        w, h = self._canvas_size()
        pad = 24.0
        cols = max(1, snap.columns)
        rows = max(1, snap.rows)
        cell_size = max(2.0, min((w - 2 * pad) / cols, (h - 2 * pad) / rows))
        board_w = cols * cell_size
        board_h = rows * cell_size
        ox = (w - board_w) / 2.0
        oy = (h - board_h) / 2.0
        self._layout = (ox, oy, cell_size, cols, rows)

    def _ensure_static_map(self, snap: ArenaSnapshot) -> None:
        w, h = self._canvas_size()
        key = (snap.map_version, w, h, snap.columns, snap.rows)
        if key == self._rendered_map_key:
            return
        self._rendered_map_key = key
        self.canvas.delete("map")
        if not snap.has_arena_state:
            return

        ox, oy, cell_size, cols, rows = self._layout
        board_w = cols * cell_size
        board_h = rows * cell_size

        # Outer drop frame + board floor
        self.canvas.create_rectangle(
            ox - 4, oy - 4, ox + board_w + 4, oy + board_h + 4,
            fill="#090d12", outline="#1f2733", width=1, tags="map",
        )
        self.canvas.create_rectangle(
            ox, oy, ox + board_w, oy + board_h,
            fill=_BG_FLOOR, outline="#3b4658", width=2, tags="map",
        )

        # Subtle checkerboard floor
        if cell_size >= 8.0:
            for ry in range(rows):
                for rx in range(cols):
                    if (rx + ry) % 2 == 1 and (
                        ry >= len(snap.grid) or rx >= len(snap.grid[ry]) or snap.grid[ry][rx] == 0
                    ):
                        x0 = ox + rx * cell_size
                        y0 = oy + ry * cell_size
                        self.canvas.create_rectangle(
                            x0, y0, x0 + cell_size, y0 + cell_size,
                            fill=_BG_FLOOR_ALT, outline="", tags="map",
                        )

        if cell_size >= 6.0:
            for c in range(1, cols):
                x = ox + c * cell_size
                self.canvas.create_line(x, oy, x, oy + board_h, fill=_BG_GRID, width=1, tags="map")
            for r in range(1, rows):
                y = oy + r * cell_size
                self.canvas.create_line(ox, y, ox + board_w, y, fill=_BG_GRID, width=1, tags="map")

        # Beveled 3D-feel walls
        for ry, row in enumerate(snap.grid):
            for rx, cell in enumerate(row):
                if cell != 0:
                    x0 = ox + rx * cell_size
                    y0 = oy + ry * cell_size
                    x1 = x0 + cell_size
                    y1 = y0 + cell_size
                    self.canvas.create_rectangle(
                        x0, y0, x1, y1, fill=_BG_WALL, outline="", tags="map",
                    )
                    if cell_size >= 6.0:
                        self.canvas.create_line(
                            x0 + 0.5, y1 - 0.5, x0 + 0.5, y0 + 0.5, x1 - 0.5, y0 + 0.5,
                            fill=_WALL_HI, width=1, tags="map",
                        )
                        self.canvas.create_line(
                            x1 - 0.5, y0 + 0.5, x1 - 0.5, y1 - 0.5, x0 + 0.5, y1 - 0.5,
                            fill=_WALL_SH, width=1, tags="map",
                        )
                    if cell_size >= 14.0:
                        inset = max(3.0, cell_size * 0.2)
                        self.canvas.create_rectangle(
                            x0 + inset, y0 + inset, x1 - inset, y1 - inset,
                            fill=_WALL_CORE, outline="", tags="map",
                        )

        # Subtle coordinate axis ticks along top and left borders
        if cell_size >= 14.0:
            step = 2 if max(cols, rows) <= 10 else 5
            for c in range(0, cols, step):
                self.canvas.create_text(
                    ox + (c + 0.5) * cell_size, oy - 11.0,
                    text=str(c), fill="#586375", font=(_FONT_MONO, 7), tags="map",
                )
            for r in range(0, rows, step):
                self.canvas.create_text(
                    ox - 11.0, oy + (r + 0.5) * cell_size,
                    text=str(r), fill="#586375", font=(_FONT_MONO, 7), tags="map",
                )

        self.canvas.tag_lower("map")

    def _cell_center(self, cx: int, cy: int) -> tuple[float, float]:
        ox, oy, cell_size, _, _ = self._layout
        return ox + (cx + 0.5) * cell_size, oy + (cy + 0.5) * cell_size

    def _draw_selection_brackets(self, gx: int, gy: int, cell_size: float, ox: float, oy: float) -> None:
        x0 = ox + gx * cell_size + 1.5
        y0 = oy + gy * cell_size + 1.5
        x1 = ox + (gx + 1) * cell_size - 1.5
        y1 = oy + (gy + 1) * cell_size - 1.5
        arm = max(4.0, min(cell_size * 0.26, (x1 - x0) * 0.4))
        color = "#f0c040"
        self.canvas.create_line(x0, y0 + arm, x0, y0, x0 + arm, y0, fill=color, width=2, tags="dynamic")
        self.canvas.create_line(x1 - arm, y0, x1, y0, x1, y0 + arm, fill=color, width=2, tags="dynamic")
        self.canvas.create_line(x0, y1 - arm, x0, y1, x0 + arm, y1, fill=color, width=2, tags="dynamic")
        self.canvas.create_line(x1 - arm, y1, x1, y1, x1, y1 - arm, fill=color, width=2, tags="dynamic")

    def _draw_label_pill(self, cx: float, cy_center: float, text: str, fg: str) -> None:
        cw, ch = self._canvas_size()
        half_w = max(14.0, len(text) * 3.1 + 5.0)
        half_h = 6.5
        lx = min(max(half_w + 4.0, cx), max(half_w + 4.0, cw - half_w - 4.0))
        ly = min(ch - 9.0, cy_center)
        self.canvas.create_rectangle(
            lx - half_w, ly - half_h, lx + half_w, ly + half_h,
            fill="#0d1117", outline="#262c36", width=1, tags="dynamic",
        )
        self.canvas.create_text(
            lx, ly, text=text, fill=fg, font=(_FONT_UI, 8), tags="dynamic",
        )

    def _draw_dynamic(self, snap: ArenaSnapshot) -> None:
        self.canvas.delete("dynamic")
        if not snap.has_arena_state:
            w, h = self._canvas_size()
            self.canvas.create_text(
                w / 2.0,
                h / 2.0,
                text=(
                    f"Waiting for arena state...\n"
                    f"Broker: {self.host}:{self.port}  |  Topic: {arena_state_topic(snap.arena_name)}"
                ),
                fill=_TEXT_MUTED,
                justify="center",
                font=(_FONT_UI, 11),
                tags="dynamic",
            )
            return

        ox, oy, cell_size, cols, rows = self._layout
        board_w = cols * cell_size
        board_h = rows * cell_size
        ordered = [snap.players[pid] for pid in snap.player_order if pid in snap.players]
        for pid, p in snap.players.items():
            if pid not in snap.player_order:
                ordered.append(p)

        # 1. Fading tapered movement trails (drawn beneath checkpoints)
        if self.show_trails_var.get():
            for p in ordered:
                if p.alive and len(p.trail) >= 2:
                    accent = player_accent_color(p.player_id)
                    n_seg = len(p.trail) - 1
                    n_buckets = min(5, n_seg)
                    for b in range(n_buckets):
                        start_idx = (b * n_seg) // n_buckets
                        end_idx = ((b + 1) * n_seg) // n_buckets
                        if end_idx <= start_idx:
                            continue
                        t = (b + 1) / n_buckets
                        alpha = 0.22 + 0.56 * t
                        width = max(1.2, cell_size * (0.06 + 0.05 * t))
                        coords: list[float] = []
                        for tx, ty in p.trail[start_idx : end_idx + 1]:
                            px, py = self._cell_center(tx, ty)
                            coords.extend((px, py))
                        self.canvas.create_line(
                            *coords,
                            fill=blend_hex(accent, _BG_FLOOR, alpha),
                            width=width,
                            capstyle="round",
                            joinstyle="round",
                            tags="dynamic",
                        )

        # 2. Checkpoints (race mode, drawn on top of trails)
        checked_set: set[str] = set()
        if self._selected_player and self._selected_player in snap.players:
            checked_set = set(snap.players[self._selected_player].checked)
        elif len(ordered) == 1:
            checked_set = set(ordered[0].checked)

        cp_inset = max(1.5, cell_size * 0.11)
        for cp in snap.checkpoints:
            x0 = ox + cp.x * cell_size + cp_inset
            y0 = oy + cp.y * cell_size + cp_inset
            x1 = ox + (cp.x + 1) * cell_size - cp_inset
            y1 = oy + (cp.y + 1) * cell_size - cp_inset
            if cp.name in checked_set:
                fill, outline, fg = "#163b25", "#3fb950", "#7ee787"
            elif cp.name == "START":
                fill, outline, fg = "#3a2c10", "#e3b341", "#f7d674"
            else:
                fill, outline, fg = "#122b44", "#58a6ff", "#a5d6ff"
            self.canvas.create_rectangle(x0, y0, x1, y1, fill=fill, outline=outline, width=1.8, tags="dynamic")
            if cell_size >= 14.0 and cp.name == "START" and cp.name not in checked_set:
                self.canvas.create_rectangle(
                    x0 + 2.5, y0 + 2.5, x1 - 2.5, y1 - 2.5, fill="", outline="#9e7a23", width=1, tags="dynamic",
                )
            elif cell_size >= 14.0 and cp.name in checked_set:
                self.canvas.create_oval(
                    x1 - 5.5, y0 + 2.0, x1 - 2.0, y0 + 5.5, fill="#3fb950", outline="", tags="dynamic",
                )
            if cell_size >= 10.0:
                label = "S" if cp.name == "START" else cp.name
                self.canvas.create_text(
                    (x0 + x1) / 2.0,
                    (y0 + y1) / 2.0,
                    text=label,
                    fill=fg,
                    font=(_FONT_UI, max(7, int(cell_size * 0.36)), "bold"),
                    tags="dynamic",
                )

        # 3. Vision range circle(s), clipped inside the arena board
        if self.view_range > 0:
            rv = self.view_range * cell_size
            show_all = self.show_vision_var.get()
            bx0, by0, bx1, by1 = ox, oy, ox + board_w, oy + board_h
            for p in ordered:
                if not p.alive:
                    continue
                if show_all or p.player_id == self._selected_player:
                    cx, cy = self._cell_center(p.x, p.y)
                    for poly in clipped_circle_polylines(cx, cy, rv, bx0, by0, bx1, by1):
                        self.canvas.create_line(
                            *poly, fill="#3b76b8", width=1, dash=(4, 4), tags="dynamic",
                        )

        # 4. Three-layer plasma fire beams + impact spark
        for p in ordered:
            if not (p.alive and p.fire and p.ammo > 0):
                continue
            ex, ey, hit = compute_fire_ray(p.x, p.y, p.dir, p.d, snap.grid, cols, rows, self.fire_range)
            cx, cy = self._cell_center(p.x, p.y)
            r = max(3.5, cell_size * 0.36)
            dx, dy = _DELTAS[p.dir]
            sx_px, sy_px = cx + dx * r * 0.85, cy + dy * r * 0.85
            ex_px, ey_px = self._cell_center(ex, ey)
            if (ex, ey) != (p.x, p.y):
                self.canvas.create_line(
                    sx_px, sy_px, ex_px, ey_px,
                    fill=blend_hex("#ff6b35", _BG_FLOOR, 0.45),
                    width=max(5.0, cell_size * 0.34),
                    capstyle="round",
                    tags="dynamic",
                )
                self.canvas.create_line(
                    sx_px, sy_px, ex_px, ey_px,
                    fill="#ff6b35",
                    width=max(2.5, cell_size * 0.17),
                    capstyle="round",
                    tags="dynamic",
                )
                self.canvas.create_line(
                    sx_px, sy_px, ex_px, ey_px,
                    fill="#fff7cc",
                    width=max(1.0, cell_size * 0.07),
                    capstyle="round",
                    tags="dynamic",
                )
            if hit:
                ir = max(4.0, cell_size * 0.38)
                self.canvas.create_oval(
                    ex_px - ir, ey_px - ir, ex_px + ir, ey_px + ir,
                    outline="#ff4d4d", width=2, tags="dynamic",
                )
                ir2 = ir * 0.48
                self.canvas.create_oval(
                    ex_px - ir2, ey_px - ir2, ex_px + ir2, ey_px + ir2,
                    fill="#fff3b0", outline="", tags="dynamic",
                )
                sp_in = ir * 0.65
                sp_out = ir * 1.15
                for sx_s, sy_s in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                    self.canvas.create_line(
                        ex_px + sx_s * sp_in,
                        ey_px + sy_s * sp_in,
                        ex_px + sx_s * sp_out,
                        ey_px + sy_s * sp_out,
                        fill="#ff9f43",
                        width=1.5,
                        tags="dynamic",
                    )

        # 5. Dead players
        show_labels = self.show_labels_var.get()
        for p in ordered:
            if p.alive:
                continue
            tx0 = ox + p.x * cell_size + 1.0
            ty0 = oy + p.y * cell_size + 1.0
            self.canvas.create_rectangle(
                tx0, ty0, tx0 + max(2.0, cell_size - 2.0), ty0 + max(2.0, cell_size - 2.0),
                fill="#2a1519", outline="", tags="dynamic",
            )
            if p.player_id == self._selected_player:
                self._draw_selection_brackets(p.x, p.y, cell_size, ox, oy)
            cx, cy = self._cell_center(p.x, p.y)
            xr = max(3.0, cell_size * 0.24)
            self.canvas.create_line(cx - xr, cy - xr, cx + xr, cy + xr, fill="#f85149", width=2, tags="dynamic")
            self.canvas.create_line(cx - xr, cy + xr, cx + xr, cy - xr, fill="#f85149", width=2, tags="dynamic")
            if show_labels and cell_size >= 12.0:
                self._draw_label_pill(cx, oy + (p.y + 1) * cell_size + 7.5, p.player_id, _TEXT_MUTED)

        # 6. Alive players
        for p in ordered:
            if not p.alive:
                continue
            cx, cy = self._cell_center(p.x, p.y)
            r = max(3.5, cell_size * 0.36)
            if p.player_id == self._selected_player:
                self._draw_selection_brackets(p.x, p.y, cell_size, ox, oy)
            if p.shield_ticks > 0:
                sh = r + max(2.5, cell_size * 0.09)
                self.canvas.create_oval(
                    cx - sh, cy - sh, cx + sh, cy + sh, outline="#56d4dd", width=2, dash=(3, 2), tags="dynamic",
                )

            # Drop shadow
            off = max(1.5, cell_size * 0.06)
            self.canvas.create_oval(
                cx - r + off, cy - r + off, cx + r + off, cy + r + off,
                fill="#080b10", outline="", tags="dynamic",
            )

            fill_hex = rgb_to_hex(p.led)
            ring_hex = player_accent_color(p.player_id)
            self.canvas.create_oval(
                cx - r - 1.0, cy - r - 1.0, cx + r + 1.0, cy + r + 1.0,
                fill="", outline="#0d1117", width=1.5, tags="dynamic",
            )
            self.canvas.create_oval(
                cx - r, cy - r, cx + r, cy + r,
                fill=fill_hex, outline=ring_hex, width=max(1.8, min(3.0, cell_size * 0.11)), tags="dynamic",
            )

            # Turret barrel notch + directional chevron
            dx, dy = _DELTAS[p.dir]
            px, py = -dy, dx
            barrel_out = r + max(2.0, cell_size * 0.08)
            self.canvas.create_line(
                cx + dx * r * 0.55,
                cy + dy * r * 0.55,
                cx + dx * barrel_out,
                cy + dy * barrel_out,
                fill=ring_hex,
                width=max(2.0, cell_size * 0.12),
                capstyle="round",
                tags="dynamic",
            )
            tip_x, tip_y = cx + dx * r * 0.72, cy + dy * r * 0.72
            w1_x, w1_y = cx - dx * r * 0.42 + px * r * 0.44, cy - dy * r * 0.42 + py * r * 0.44
            tail_x, tail_y = cx - dx * r * 0.14, cy - dy * r * 0.14
            w2_x, w2_y = cx - dx * r * 0.42 - px * r * 0.44, cy - dy * r * 0.42 - py * r * 0.44
            self.canvas.create_polygon(
                tip_x, tip_y, w1_x, w1_y, tail_x, tail_y, w2_x, w2_y,
                fill=contrast_color(p.led), outline="", tags="dynamic",
            )

            # Mini HP bar snugly above bot (clamped inside top border)
            if cell_size >= 12.0:
                bw = max(16.0, cell_size * 0.85)
                bh = max(3.5, min(5.5, cell_size * 0.15))
                bx0 = cx - bw / 2.0
                by0 = max(oy + 2.0, cy - r - bh - 4.0)
                self.canvas.create_rectangle(
                    bx0 - 1.0, by0 - 1.0, bx0 + bw + 1.0, by0 + bh + 1.0,
                    fill="#21262d", outline="#090d12", width=1, tags="dynamic",
                )
                ratio = min(1.0, max(0.0, p.life / max(1, snap.max_life)))
                if ratio > 0:
                    self.canvas.create_rectangle(
                        bx0, by0, bx0 + bw * ratio, by0 + bh,
                        fill=health_color(p.life, snap.max_life), outline="", tags="dynamic",
                    )

            if show_labels and cell_size >= 10.0:
                self._draw_label_pill(cx, oy + (p.y + 1) * cell_size + 7.5, p.player_id, _TEXT)

    def _apply_tree_headings(self, mode: str) -> None:
        if mode == self._last_mode_rendered:
            return
        self._last_mode_rendered = mode
        if mode == "race":
            headings = {"rank": "#", "player": "Player", "stat1": "CP", "stat2": "Moves", "score": "Score"}
        else:
            headings = {"rank": "#", "player": "Player", "stat1": "HP", "stat2": "Ammo", "score": "Score"}
        for col, text in headings.items():
            self.tree.heading(col, text=text)

    def _ordered_for_table(self, snap: ArenaSnapshot) -> list[PlayerSnapshot]:
        players = list(snap.players.values())
        if snap.mode == "race":
            players.sort(
                key=lambda p: (
                    0 if p.rank > 0 else 1,
                    p.rank if p.rank > 0 else 999_999,
                    -len(p.checked),
                    p.n_move,
                    p.player_id,
                ),
            )
        else:
            players.sort(
                key=lambda p: (
                    0 if p.alive else 1,
                    p.rank if p.rank > 0 else 999_999,
                    -p.score,
                    -p.life,
                    p.player_id,
                ),
            )
        return players

    def _update_tree(self, snap: ArenaSnapshot) -> None:
        self._apply_tree_headings(snap.mode)
        ordered = self._ordered_for_table(snap)
        desired_ids = [p.player_id for p in ordered]
        total_cp = len(snap.checkpoints)

        self._syncing_tree = True
        try:
            existing = set(self.tree.get_children())
            for item_id in existing - set(desired_ids):
                self.tree.delete(item_id)

            for idx, p in enumerate(ordered):
                rank_text = str(p.rank) if p.rank > 0 else "-"
                name_text = p.player_id if not p.from_range_only else f"{p.player_id} (~)"
                if snap.mode == "race":
                    stat1 = f"{len(p.checked)}/{total_cp}" if total_cp > 0 else str(len(p.checked))
                    stat2 = str(p.n_move)
                else:
                    if not p.alive:
                        stat1 = "DEAD"
                    elif p.shield_ticks > 0:
                        stat1 = f"[S] {p.life}"
                    else:
                        stat1 = str(p.life)
                    stat2 = str(p.ammo)
                values = (rank_text, name_text, stat1, stat2, str(p.score))
                row_tag = "dead" if not p.alive else ("shield" if p.shield_ticks > 0 else "alive")
                if p.player_id in existing:
                    self.tree.item(p.player_id, values=values, tags=(row_tag,))
                else:
                    self.tree.insert("", "end", iid=p.player_id, values=values, tags=(row_tag,))
                self.tree.move(p.player_id, "", idx)

            self._sync_tree_selection(snap)
        finally:
            self._syncing_tree = False

    def _sync_tree_selection(self, snap: ArenaSnapshot) -> None:
        prev_flag = self._syncing_tree
        self._syncing_tree = True
        try:
            if (
                self._selected_player
                and self._selected_player in snap.players
                and self.tree.exists(self._selected_player)
            ):
                self.tree.selection_set(self._selected_player)
            else:
                sel = self.tree.selection()
                if sel:
                    self.tree.selection_remove(*sel)
        finally:
            self._syncing_tree = prev_flag

    def _draw_meter(self, canvas: tk.Canvas, value: int, maximum: int, color: str) -> None:
        canvas.delete("all")
        w = max(80, int(canvas.winfo_width()))
        h = max(10, int(canvas.winfo_height()))
        ratio = min(1.0, max(0.0, value / max(1, maximum)))
        if ratio > 0:
            canvas.create_rectangle(0, 0, w * ratio, h, fill=color, outline="")

    def _update_inspector(self, snap: ArenaSnapshot) -> None:
        p = snap.players.get(self._selected_player) if self._selected_player else None
        self._insp_swatch.delete("all")
        if p is None:
            self._insp_swatch.create_oval(2, 2, 14, 14, outline=_BORDER, width=1.5)
            self._insp_title.configure(text="No player selected", fg=_TEXT)
            self._insp_status.configure(text="", fg=_TEXT_MUTED)
            self._insp_pos.configure(text="Click a player on the grid or list")
            self._draw_meter(self._hp_bar, 0, 1, "#30363d")
            self._hp_val.configure(text="-")
            self._draw_meter(self._ammo_bar, 0, 1, "#30363d")
            self._ammo_val.configure(text="-")
            self._insp_stats.configure(text="")
            self._insp_extra.configure(text="")
            return

        if not p.alive:
            self._insp_swatch.create_oval(2, 2, 14, 14, fill="#2a1519", outline="#f85149", width=1.5)
            self._insp_swatch.create_line(5, 5, 11, 11, fill="#f85149", width=1.5)
            self._insp_swatch.create_line(5, 11, 11, 5, fill="#f85149", width=1.5)
        else:
            self._insp_swatch.create_oval(
                2, 2, 14, 14,
                fill=rgb_to_hex(p.led),
                outline=player_accent_color(p.player_id),
                width=2,
            )

        self._insp_title.configure(text=p.player_id, fg=player_accent_color(p.player_id))
        if not p.alive:
            self._insp_status.configure(text="DEAD", fg="#f85149")
        elif p.shield_ticks > 0:
            self._insp_status.configure(text=f"SHIELD ({p.shield_ticks}t)", fg="#56d4dd")
        else:
            self._insp_status.configure(text="ALIVE", fg="#3fb950")

        dir_label = _DIR_LABELS[p.dir] if 0 <= p.dir < 4 else "?"
        fire_txt = "  |  FIRING" if (p.alive and p.fire and p.ammo > 0) else ""
        self._insp_pos.configure(text=f"Pos: ({p.x}, {p.y})  Facing: {dir_label}{fire_txt}")

        self._draw_meter(self._hp_bar, p.life, snap.max_life, health_color(p.life, snap.max_life))
        self._hp_val.configure(text=f"{p.life}/{snap.max_life}")
        self._draw_meter(self._ammo_bar, p.ammo, snap.max_ammo, "#58a6ff")
        self._ammo_val.configure(text=f"{p.ammo}/{snap.max_ammo}")

        rank_txt = str(p.rank) if p.rank > 0 else "-"
        self._insp_stats.configure(
            text=(
                f"Rank: {rank_txt}   Score: {p.score}\n"
                f"Kills: {p.n_kill}  Hits: {p.n_hit}  Shots: {p.n_fire}  Deaths: {p.n_death}\n"
                f"Moves: {p.n_move}  Collisions: {p.n_collision}"
            ),
        )
        extras: list[str] = []
        if snap.mode == "race":
            checked_str = ", ".join(p.checked) if p.checked else "none"
            extras.append(f"Checkpoints ({len(p.checked)}/{len(snap.checkpoints)}): {checked_str}")
        if p.info:
            extras.append(f"Info: {p.info}")
        if p.from_range_only:
            extras.append("Observed via neighbor range only (no direct MQTT state yet)")
        self._insp_extra.configure(text="\n".join(extras))

    def _update_events(self, snap: ArenaSnapshot) -> None:
        if snap.events == self._last_events_rendered:
            return
        self._last_events_rendered = snap.events
        self.events_text.configure(state="normal")
        self.events_text.delete("1.0", "end")
        for idx, ev in enumerate(snap.events):
            if idx > 0:
                self.events_text.insert("end", "\n")
            self.events_text.insert("end", f"[t={ev.tick}] ", "ts")
            self.events_text.insert("end", ev.text, event_tag(ev.text))
        if snap.events:
            self.events_text.see("end")
        self.events_text.configure(state="disabled")


# ------------------------------------------------------------------ CLI & runner


@dataclass(frozen=True, slots=True)
class ViewerSettings:
    """Validated connection and display configuration for the MQTT viewer."""

    host: str = "127.0.0.1"
    port: int = 1883
    arena: str = "arena"
    username: str | None = None
    password: str | None = None
    fps: int = 20
    fire_range: int = 6
    view_range: float = 8.0
    show_trails: bool = True

    def __post_init__(self) -> None:
        if not self.host:
            raise ConfigError("host must not be empty")
        if not is_valid_id(self.arena):
            raise ConfigError(f"ARENA must be 1..32 characters of [A-Za-z0-9_-], got {self.arena!r}")
        if type(self.port) is not int or not 0 < self.port < 65536:
            raise ConfigError(f"BROKERPORT out of range: {self.port}")
        if type(self.fps) is not int or not 1 <= self.fps <= 60:
            raise ConfigError(f"fps must be between 1 and 60, got {self.fps}")
        if type(self.fire_range) is not int or self.fire_range < 0:
            raise ConfigError(f"fire_range must be >= 0, got {self.fire_range}")
        if type(self.view_range) not in (int, float) or not math.isfinite(self.view_range) or self.view_range < 0:
            raise ConfigError(f"view_range must be >= 0, got {self.view_range}")


def resolve_settings(
    *,
    env_path: str | os.PathLike[str] | None = None,
    host: str | None = None,
    port: int | None = None,
    arena: str | None = None,
    username: str | None = None,
    password: str | None = None,
    fps: int = 20,
    fire_range: int = 6,
    view_range: float = 8.0,
    show_trails: bool = True,
) -> ViewerSettings:
    """Resolve viewer settings with precedence: CLI > env > ``.env`` > defaults."""
    if env_path is not None:
        env_file = Path(env_path)
        if not env_file.is_file():
            raise ConfigError(f"Settings file not found: {env_file}")
        file_values = dotenv_values(env_file)
    else:
        default_env = base_dir / ".env"
        file_values = dotenv_values(default_env) if default_env.is_file() else {}

    # Ignore Windows' built-in USERNAME env var unless MQTT env settings are actually present.
    has_mqtt_env = bool(os.environ.get("BROKERADDRESS") or os.environ.get("PASSWORD"))
    env_host = os.environ.get("BROKERADDRESS") or None
    env_port = os.environ.get("BROKERPORT") or None
    env_arena = os.environ.get("ARENA") or None
    env_username = (os.environ.get("USERNAME") or None) if has_mqtt_env else None
    env_password = os.environ.get("PASSWORD") or None

    resolved_host = (
        host if host is not None else (env_host or (file_values.get("BROKERADDRESS") or None) or "127.0.0.1")
    )
    raw_port: Any = port if port is not None else (env_port or (file_values.get("BROKERPORT") or None) or 1883)
    try:
        resolved_port = int(raw_port)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"BROKERPORT must be an integer: {exc}") from exc

    resolved_arena = arena if arena is not None else (env_arena or (file_values.get("ARENA") or None) or "arena")
    resolved_username = (
        username if username is not None else (env_username or (file_values.get("USERNAME") or None))
    )
    resolved_password = (
        password if password is not None else (env_password or (file_values.get("PASSWORD") or None))
    )

    return ViewerSettings(
        host=resolved_host,
        port=resolved_port,
        arena=resolved_arena,
        username=resolved_username,
        password=resolved_password,
        fps=fps,
        fire_range=fire_range,
        view_range=view_range,
        show_trails=show_trails,
    )


def run_viewer(settings: ViewerSettings) -> int:
    """Start the MQTT subscriber and open the Tkinter arena viewer window."""
    tk, _ = _import_tk()
    store = ArenaStateStore(settings.arena)
    subscriber = ArenaSubscriber(
        store,
        host=settings.host,
        port=settings.port,
        username=settings.username,
        password=settings.password,
    )
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise RuntimeError(f"cannot open GUI window: {exc}") from exc
    app = ArenaViewerApp(
        root,
        store,
        host=settings.host,
        port=settings.port,
        fps=settings.fps,
        fire_range=settings.fire_range,
        view_range=settings.view_range,
        show_trails=settings.show_trails,
    )

    def _on_close() -> None:
        app.stop_polling()
        subscriber.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    subscriber.start()
    app.start_polling()
    try:
        root.mainloop()
    except KeyboardInterrupt:
        logger.info("viewer interrupted")
    finally:
        app.stop_polling()
        subscriber.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for ``python -m arena.viewer``."""
    p = argparse.ArgumentParser(
        prog="python -m arena.viewer",
        description="Real-time Tkinter graphical viewer for a ludx/pytactx arena over MQTT (read-only).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    n = p.add_argument_group("network")
    n.add_argument("--host", default=None, help="MQTT broker address (default: BROKERADDRESS or 127.0.0.1)")
    n.add_argument("--port", type=int, default=None, help="MQTT broker port (default: BROKERPORT or 1883)")
    n.add_argument("--arena", default=None, help="arena name (default: ARENA or 'arena')")
    n.add_argument("--username", default=None, help="MQTT username (default: USERNAME from .env if set)")
    n.add_argument("--password", default=None, help="MQTT password (default: PASSWORD from .env if set)")
    n.add_argument("--env", dest="env_path", default=None, metavar="PATH", help="optional .env file path")

    d = p.add_argument_group("display")
    d.add_argument("--fps", type=int, default=20, help="UI refresh rate (1..60)")
    d.add_argument("--fire-range", type=int, default=6, help="default ray length when target distance d=0")
    d.add_argument("--view-range", type=float, default=8.0, help="vision circle radius in tiles")
    d.add_argument("--no-trails", action="store_true", help="hide movement trails initially")
    d.add_argument("-v", "--verbose", action="count", default=0, help="-v: INFO, -vv: DEBUG")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for ``python -m arena.viewer``."""
    utf8_console()
    args = build_parser().parse_args(argv)
    level = logging.WARNING if args.verbose == 0 else logging.INFO if args.verbose == 1 else logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = resolve_settings(
            env_path=args.env_path,
            host=args.host,
            port=args.port,
            arena=args.arena,
            username=args.username,
            password=args.password,
            fps=args.fps,
            fire_range=args.fire_range,
            view_range=args.view_range,
            show_trails=not args.no_trails,
        )
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        return run_viewer(settings)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
