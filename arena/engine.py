"""Pure game engine of the virtual arena (see docs/CONTRACTS.md, section 5).

The engine knows nothing about MQTT: an adapter feeds it decoded request dicts with
:meth:`Arena.handle_request`, calls :meth:`Arena.tick` every ``tick_seconds`` and publishes
:meth:`Arena.player_state` / :meth:`Arena.arena_state`. Everything is deterministic for a fixed
``ArenaConfig.seed``. No I/O, no threads: the caller serialises access.

Requests come from the network and are untrusted: every value is type- and range-checked, and
invalid keys are ignored with a (rate-limited) warning.
"""

from __future__ import annotations

import logging
import math
import random
import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
# dir -> (dx, dy): 0 EAST, 1 NORTH, 2 WEST, 3 SOUTH (y grows to the south).
_DELTAS: tuple[tuple[int, int], ...] = ((1, 0), (0, -1), (-1, 0), (0, 1))
_WARNINGS_PER_PLAYER = 5  # further warnings for the same player are logged at DEBUG level
_MAX_FIRE_POINTS = 10_000  # a ``fire`` point list longer than this is refused
_INT32 = 2**31 - 1
_MAP_ATTEMPTS = 20
START = "START"


class Mode(str, Enum):  # noqa: UP042 - the contract fixes ``(str, Enum)``
    """Game mode."""

    RACE = "race"
    COMBAT = "combat"


class ArenaError(Exception):
    """Base class of arena errors."""


class ArenaFullError(ArenaError):
    """No room for another player (``max_players`` reached or no free tile to spawn on)."""


def _check_int(name: str, value: Any, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an int in [{low}, {high}], got {value!r}")


def _check_float(name: str, value: Any, low: float, high: float) -> None:
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be a number in [{low}, {high}], got {value!r}")


def is_valid_id(player_id: Any) -> bool:
    """True if ``player_id`` is 1–32 chars of ``[A-Za-z0-9_-]`` (safe inside an MQTT topic)."""
    return isinstance(player_id, str) and _ID_RE.fullmatch(player_id) is not None


@dataclass(frozen=True)
class ArenaConfig:
    """Static arena settings. ``players_collide=None`` means: True in combat, False in race."""

    name: str = "arena"
    mode: Mode = Mode.COMBAT
    columns: int = 30
    rows: int = 30
    n_checkpoints: int = 10
    wall_density: float = 0.0
    seed: int | None = None
    fire_range: int = 6
    view_range: float = 8.0
    fire_damage: int = 10
    max_life: int = 100
    max_ammo: int = 100
    kill_life_bonus: int = 20
    respawn: bool = False
    respawn_ticks: int = 30
    spawn_protection_ticks: int = 0
    """After (re)spawning, a player cannot be hurt for this many ticks, or until it fires."""
    players_collide: bool | None = None
    max_players: int = 32
    tick_seconds: float = 0.1

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", Mode(self.mode))
        if not is_valid_id(self.name):
            raise ValueError(f"invalid arena name {self.name!r}")
        _check_int("columns", self.columns, 1, 1000)
        _check_int("rows", self.rows, 1, 1000)
        _check_int("n_checkpoints", self.n_checkpoints, 0, 1000)
        _check_float("wall_density", self.wall_density, 0.0, 0.9)
        if self.seed is not None and type(self.seed) is not int:
            raise ValueError(f"seed must be an int or None, got {self.seed!r}")
        _check_int("fire_range", self.fire_range, 0, 1000)
        _check_float("view_range", self.view_range, 0.0, 1e6)
        _check_int("fire_damage", self.fire_damage, 0, _INT32)
        _check_int("max_life", self.max_life, 1, _INT32)
        _check_int("max_ammo", self.max_ammo, 0, _INT32)
        _check_int("kill_life_bonus", self.kill_life_bonus, 0, _INT32)
        _check_int("respawn_ticks", self.respawn_ticks, 0, _INT32)
        _check_int("spawn_protection_ticks", self.spawn_protection_ticks, 0, _INT32)
        _check_int("max_players", self.max_players, 1, 10_000)
        _check_float("tick_seconds", self.tick_seconds, 1e-4, 3600.0)
        if type(self.respawn) is not bool:
            raise ValueError("respawn must be a bool")
        if self.players_collide is not None and type(self.players_collide) is not bool:
            raise ValueError("players_collide must be a bool or None")

    @property
    def collide(self) -> bool:
        """Effective ``players_collide`` (mode default when None)."""
        if self.players_collide is None:
            return self.mode is Mode.COMBAT
        return self.players_collide


@dataclass
class _Pending:
    """Validated requests received since the last tick, merged in arrival order."""

    move_kind: str | None = None  # "abs" (x/y) or "rel" (dx/dy)
    move_a: int | None = None  # x or dx
    move_b: int | None = None  # y or dy
    dir: int | None = None
    fire: bool | None = None
    weapon: int | None = None
    die: bool = False
    led: tuple[int, int, int] | None = None
    n_exe: int = 0


@dataclass
class _Player:
    player_id: str
    created_tick: int
    x: int = 0
    y: int = 0
    dir: int = 0
    vx: int = 0
    vy: int = 0
    life: int = 0
    ammo: int = 0
    alive: bool = True
    dest: tuple[int, int] | None = None
    fire: bool = False
    weapon: int = 0
    led: tuple[int, int, int] = (255, 255, 255)
    info: str = ""
    score: int = 0
    rank: int = 0
    finished: bool = False
    respawn_at: int | None = None
    protected_until: int = 0
    loot: int = 0  # ammo left by this player when it died, until a killer collects it
    last_checked: str = ""
    checked: list[str] = field(default_factory=list)
    checked_at: list[int] = field(default_factory=list)
    n_fire: int = 0
    n_hit: int = 0
    n_collision: int = 0
    n_move: int = 0
    n_kill: int = 0
    n_exe: int = 0
    n_death: int = 0
    warnings: int = 0
    pending: _Pending = field(default_factory=_Pending)


class Arena:
    """Grid arena simulation (race or combat). See the module docstring."""

    def __init__(self, config: ArenaConfig | None = None) -> None:
        self.config: ArenaConfig = config if config is not None else ArenaConfig()
        self.tick_count: int = 0
        self._paused = False
        self._rng = random.Random(self.config.seed)
        self._players: dict[str, _Player] = {}  # insertion order = join order
        self._info = ""
        self._winner: str | None = None
        self._n_finished = 0
        self._dead_ids: set[str] = set()  # removed while dead without respawn: may not rejoin
        self._last_full_warning: int | None = None  # tick of the last "arena full" warning (log throttling)
        self._grid: list[list[int]] = []
        self._checkpoints: dict[str, tuple[int, int]] = {}  # name -> (x, y), "START" first
        self._generate_map()

    # ------------------------------------------------------------------ properties
    @property
    def paused(self) -> bool:
        """While paused, requests are still queued but :meth:`tick` does nothing."""
        return self._paused

    @paused.setter
    def paused(self, value: bool) -> None:
        self._paused = bool(value)

    @property
    def grid(self) -> tuple[tuple[int, ...], ...]:
        """Immutable copy of the map, ``grid[y][x]`` (0 free, 1 wall)."""
        return tuple(tuple(row) for row in self._grid)

    @property
    def checkpoints(self) -> dict[str, dict[str, int]]:
        """Fresh ``{name: {x, y, i}}`` dict (empty in combat mode)."""
        return {name: {"x": x, "y": y, "i": i} for i, (name, (x, y)) in enumerate(self._checkpoints.items())}

    # ------------------------------------------------------------------ map
    def _generate_map(self) -> None:
        cfg = self.config
        needed = cfg.n_checkpoints + 1 if cfg.mode is Mode.RACE else 1
        for _ in range(_MAP_ATTEMPTS):
            grid = [
                [1 if self._rng.random() < cfg.wall_density else 0 for _ in range(cfg.columns)] for _ in range(cfg.rows)
            ]
            component = self._largest_component(grid)
            if len(component) < needed:
                continue
            # Wall off every free tile outside the largest component: all free tiles become connected.
            for y in range(cfg.rows):
                for x in range(cfg.columns):
                    if grid[y][x] == 0 and (x, y) not in component:
                        grid[y][x] = 1
            self._grid = grid
            if cfg.mode is Mode.RACE:
                free = sorted(component, key=lambda p: (p[1], p[0]))
                tiles = self._rng.sample(free, needed)
                names = [START] + [str(i) for i in range(1, needed)]
                self._checkpoints = dict(zip(names, tiles, strict=True))
            return
        raise ArenaError(f"could not generate a {cfg.columns}x{cfg.rows} map with {needed} connected free tiles")

    @staticmethod
    def _largest_component(grid: list[list[int]]) -> set[tuple[int, int]]:
        rows, cols = len(grid), len(grid[0])
        seen: set[tuple[int, int]] = set()
        best: set[tuple[int, int]] = set()
        for sy in range(rows):
            for sx in range(cols):
                if grid[sy][sx] or (sx, sy) in seen:
                    continue
                comp = {(sx, sy)}
                queue = deque([(sx, sy)])
                while queue:
                    x, y = queue.popleft()
                    for dx, dy in _DELTAS:
                        nx, ny = x + dx, y + dy
                        if 0 <= nx < cols and 0 <= ny < rows and not grid[ny][nx] and (nx, ny) not in comp:
                            comp.add((nx, ny))
                            queue.append((nx, ny))
                seen |= comp
                if len(comp) > len(best):
                    best = comp
        return best

    def _in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.config.columns and 0 <= y < self.config.rows

    def _is_free(self, x: int, y: int) -> bool:
        return self._in_bounds(x, y) and self._grid[y][x] == 0

    def _occupant(self, x: int, y: int, exclude: _Player | None = None) -> _Player | None:
        """First alive player (join order) on the tile, or None."""
        for p in self._players.values():
            if p.alive and p is not exclude and p.x == x and p.y == y:
                return p
        return None

    # ------------------------------------------------------------------ players
    def add_player(self, player_id: str) -> None:
        """Add and spawn a player. Idempotent. ValueError on an invalid id, ArenaFullError if full."""
        if not is_valid_id(player_id):
            raise ValueError(f"invalid player id {player_id!r}")
        if player_id in self._players:
            return
        if player_id in self._dead_ids:
            raise ArenaError(f"player {player_id} is dead and cannot rejoin (no respawn)")
        if len(self._players) >= self.config.max_players:
            raise ArenaFullError(f"arena full ({self.config.max_players} players)")
        player = _Player(player_id=player_id, created_tick=self.tick_count)
        spawn = self._spawn_tile()
        if spawn is None:
            raise ArenaFullError("no free tile to spawn on")
        self._players[player_id] = player
        self._revive(player, spawn)
        player.info = "welcome"
        self._update_ranks()
        logger.info("player %s joined arena %s at (%s, %s)", player_id, self.config.name, player.x, player.y)

    def remove_player(self, player_id: str) -> None:
        """Remove a player. KeyError if unknown. Without respawn, a dead player may not rejoin later."""
        player = self._players.pop(player_id)
        if not player.alive and not self.config.respawn:
            self._dead_ids.add(player_id)
        if self._winner == player_id:
            self._winner = None
        self._update_ranks()
        logger.info("player %s left arena %s", player_id, self.config.name)

    def has_player(self, player_id: str) -> bool:
        return player_id in self._players

    def players(self) -> tuple[str, ...]:
        """Player ids in join order."""
        return tuple(self._players)

    def place_player(self, player_id: str, x: int, y: int) -> None:
        """Test helper: teleport a player (no checkpoint check, destination cleared).

        ValueError if the tile is a wall, out of the grid, or held by another player when players collide.
        """
        player = self._players[player_id]
        if not self._is_free(x, y):
            raise ValueError(f"tile ({x}, {y}) is not free")
        if self.config.collide and self._occupant(x, y, exclude=player) is not None:
            raise ValueError(f"tile ({x}, {y}) is occupied")
        player.x, player.y = x, y
        player.dest = None

    def set_wall(self, x: int, y: int, wall: bool = True) -> None:
        """Test helper: set or clear a wall. ValueError outside the grid or on a player/checkpoint tile."""
        if not self._in_bounds(x, y):
            raise ValueError(f"tile ({x}, {y}) is outside the grid")
        if wall and (self._occupant(x, y) is not None or (x, y) in self._checkpoints.values()):
            raise ValueError(f"tile ({x}, {y}) holds a player or a checkpoint")
        self._grid[y][x] = 1 if wall else 0

    def _spawn_tile(self) -> tuple[int, int] | None:
        """Spawn tile: START in race mode, else a random free unoccupied tile (None if there is none)."""
        if self.config.mode is Mode.RACE:
            return self._checkpoints[START]
        occupied = {(p.x, p.y) for p in self._players.values() if p.alive}
        free = [
            (x, y)
            for y in range(self.config.rows)
            for x in range(self.config.columns)
            if self._grid[y][x] == 0 and (x, y) not in occupied
        ]
        return self._rng.choice(free) if free else None

    def _revive(self, player: _Player, tile: tuple[int, int]) -> None:
        player.x, player.y = tile
        player.alive = True
        player.life = self.config.max_life
        player.ammo = self.config.max_ammo
        player.dest = None
        player.fire = False
        player.vx = player.vy = 0
        player.respawn_at = None
        player.protected_until = self.tick_count + self.config.spawn_protection_ticks

    # ------------------------------------------------------------------ requests
    def _warn(self, player: _Player | None, msg: str, *args: Any) -> None:
        if player is not None:
            player.warnings += 1
            if player.warnings > _WARNINGS_PER_PLAYER:
                logger.debug(msg, *args)
                return
        logger.warning(msg, *args)

    def handle_request(self, player_id: str, request: Mapping[str, Any]) -> None:
        """Validate and queue a request dict; it is applied at the next :meth:`tick`.

        An unknown (valid) player id is added first. Invalid ids, a full arena, a non-mapping request
        and invalid values are logged and ignored; this method never raises for bad input.
        """
        if not is_valid_id(player_id):
            logger.warning("request with invalid player id %r ignored", str(player_id)[:40])
            return
        if not isinstance(request, Mapping):
            logger.warning("request from %s is not a mapping (%s), ignored", player_id, type(request).__name__)
            return
        if player_id not in self._players:
            try:
                self.add_player(player_id)
            except ArenaFullError as exc:
                # Attackers choose the ids, so a per-player limit does not bound this log: throttle it.
                if self._last_full_warning is None or self.tick_count - self._last_full_warning >= 100:
                    self._last_full_warning = self.tick_count
                    logger.warning("cannot add player %s: %s (further refusals logged at debug level)", player_id, exc)
                else:
                    logger.debug("cannot add player %s: %s", player_id, exc)
                return
            except ArenaError as exc:
                logger.debug("cannot add player %s: %s", player_id, exc)
                return
        player = self._players[player_id]
        if not player.alive and not self.config.respawn:
            logger.debug("request from dead player %s ignored", player_id)
            return
        self._merge(player, request)

    def _get_int(self, player: _Player, request: Mapping[str, Any], key: str, low: int, high: int) -> int | None:
        if key not in request:
            return None
        value = request[key]
        if type(value) is not int or not low <= value <= high:
            self._warn(player, "player %s: invalid %r value %.40r ignored", player.player_id, key, value)
            return None
        return value

    def _merge(self, player: _Player, request: Mapping[str, Any]) -> None:
        pending = player.pending
        cols, rows = self.config.columns, self.config.rows
        span = max(cols, rows)
        x = self._get_int(player, request, "x", 0, cols - 1)
        y = self._get_int(player, request, "y", 0, rows - 1)
        dx = self._get_int(player, request, "dx", -span, span)
        dy = self._get_int(player, request, "dy", -span, span)
        if x is not None or y is not None:
            if pending.move_kind != "abs":
                pending.move_kind, pending.move_a, pending.move_b = "abs", None, None
            pending.move_a = x if x is not None else pending.move_a
            pending.move_b = y if y is not None else pending.move_b
        if dx is not None or dy is not None:  # dx/dy win over x/y in the same request
            pending.move_kind, pending.move_a, pending.move_b = "rel", dx or 0, dy or 0
        direction = self._get_int(player, request, "dir", 0, 3)
        if direction is not None:
            pending.dir = direction
        weapon = self._get_int(player, request, "weapon", -_INT32, _INT32)
        if weapon is not None:
            pending.weapon = weapon
        if "fire" in request:
            fire = request["fire"]
            if type(fire) is bool:
                pending.fire = fire
            elif isinstance(fire, list | tuple) and len(fire) <= _MAX_FIRE_POINTS:
                pending.fire = len(fire) > 0  # a fire path: fire straight
            else:
                self._warn(player, "player %s: invalid 'fire' value ignored", player.player_id)
        if "die" in request:
            die = request["die"]
            if type(die) is bool:
                pending.die = pending.die or die
            else:
                self._warn(player, "player %s: invalid 'die' value %.40r ignored", player.player_id, die)
        if "led" in request:
            led = request["led"]
            if (
                isinstance(led, list | tuple)
                and len(led) == 3
                and all(type(c) is int and 0 <= c <= 255 for c in led)
            ):
                pending.led = (led[0], led[1], led[2])
            else:
                self._warn(player, "player %s: invalid 'led' value ignored", player.player_id)
        if "nExe" in request:
            pending.n_exe += 1
        for key in ("ruleArena", "rulePlayer"):
            if key in request:
                logger.info("player %s: %s request ignored (not supported)", player.player_id, key)

    def _apply_pending(self, player: _Player) -> None:
        pending, player.pending = player.pending, _Pending()
        if not player.alive:
            return
        player.n_exe += pending.n_exe
        if pending.led is not None:
            player.led = pending.led
        if pending.weapon is not None:
            player.weapon = pending.weapon
        if pending.dir is not None:
            player.dir = pending.dir
        if pending.fire is not None:
            player.fire = pending.fire
        if pending.move_kind == "abs":
            tx = pending.move_a if pending.move_a is not None else player.x
            ty = pending.move_b if pending.move_b is not None else player.y
            player.dest = None if (tx, ty) == (player.x, player.y) else (tx, ty)
        elif pending.move_kind == "rel":
            tx, ty = player.x + (pending.move_a or 0), player.y + (pending.move_b or 0)
            player.dest = None if (tx, ty) == (player.x, player.y) else (tx, ty)
        if pending.die:
            self._kill(player, killer=None)

    # ------------------------------------------------------------------ simulation
    def tick(self) -> None:
        """Advance the simulation by one tick (no-op while paused)."""
        if self._paused:
            return
        self.tick_count += 1
        players = list(self._players.values())
        for p in players:
            self._apply_pending(p)
        for p in players:
            if p.alive:
                self._step(p)
        self._fire_phase([p for p in players if p.alive and p.fire and p.ammo > 0])
        if self.config.respawn:
            for p in players:
                if not p.alive and p.respawn_at is not None and self.tick_count >= p.respawn_at:
                    tile = self._spawn_tile()
                    if tile is not None:
                        self._revive(p, tile)
                        p.info = "respawned"
        self._update_ranks()
        self._check_winner()

    def _step(self, p: _Player) -> None:
        p.vx = p.vy = 0
        if p.dest is None:
            return
        rx, ry = p.dest[0] - p.x, p.dest[1] - p.y
        if rx == 0 and ry == 0:
            p.dest = None
            return
        if abs(rx) >= abs(ry):
            sx, sy = (1 if rx > 0 else -1), 0
        else:
            sx, sy = 0, (1 if ry > 0 else -1)
        move_dir = _DELTAS.index((sx, sy))
        if p.dir != move_dir:
            p.dir = move_dir  # the tick is spent turning
            return
        nx, ny = p.x + sx, p.y + sy
        if not self._is_free(nx, ny) or (self.config.collide and self._occupant(nx, ny, exclude=p) is not None):
            p.n_collision += 1
            p.dest = None
            return
        p.x, p.y, p.vx, p.vy = nx, ny, sx, sy
        p.n_move += 1
        if (nx, ny) == p.dest:
            p.dest = None
        if self.config.mode is Mode.RACE:
            self._check_checkpoint(p)

    def _check_checkpoint(self, p: _Player) -> None:
        if p.finished:
            return
        tile = (p.x, p.y)
        for name, pos in self._checkpoints.items():
            if pos == tile and name not in p.checked:
                p.checked.append(name)
                p.checked_at.append(self.tick_count)
                p.last_checked = name
                p.info = f"checkpoint {name} checked ({len(p.checked)}/{len(self._checkpoints)})"
        if tile == self._checkpoints[START] and len(p.checked) == len(self._checkpoints):
            self._n_finished += 1
            p.finished = True
            p.rank = self._n_finished
            p.score = 1000 // p.rank
            p.info = f"race finished, rank {p.rank}"
            self._info = f"{p.player_id} finished the race, rank {p.rank}"
            logger.info("player %s finished the race, rank %s", p.player_id, p.rank)

    def _ray(self, p: _Player) -> tuple[int, _Player | None]:
        """First alive other player in front of ``p`` within fire_range, walls block: (distance, player)."""
        dx, dy = _DELTAS[p.dir]
        x, y = p.x, p.y
        for dist in range(1, self.config.fire_range + 1):
            x, y = x + dx, y + dy
            if not self._is_free(x, y):
                break
            target = self._occupant(x, y, exclude=p)
            if target is not None:
                return dist, target
        return 0, None

    def _fire_phase(self, shooters: list[_Player]) -> None:
        """Resolve every shot of the tick simultaneously, so the join order never decides a duel.

        All shooters spend their ammo and lose their spawn shield first, then every ray is traced on the
        positions of this tick, then damage is applied, then deaths: two players killing each other both die.
        """
        for p in shooters:
            p.ammo -= 1
            p.n_fire += 1
            p.protected_until = 0  # firing ends the spawn protection
        hits: list[tuple[_Player, _Player]] = []
        for p in shooters:
            _, target = self._ray(p)
            if target is not None and self.tick_count >= target.protected_until:
                hits.append((p, target))  # a protected player stops the shot without damage
        killers: dict[str, _Player] = {}
        for shooter, target in hits:
            target.life -= self.config.fire_damage
            shooter.n_hit += 1
            if target.life <= 0:
                killers.setdefault(target.player_id, shooter)  # first hit in join order gets the credit
        victims = [self._players[pid] for pid in killers]
        for victim in victims:
            self._kill(victim, killer=None)
        for victim in victims:
            killer = killers[victim.player_id]
            self._reward_kill(killer, victim, alive=killer.alive)

    def _kill(self, victim: _Player, killer: _Player | None) -> None:
        victim.alive = False
        victim.life = 0
        victim.fire = False
        victim.dest = None
        victim.vx = victim.vy = 0
        victim.n_death += 1
        victim.respawn_at = self.tick_count + self.config.respawn_ticks if self.config.respawn else None
        victim.info = "you died"
        victim.loot = victim.ammo
        victim.ammo = 0
        if killer is not None:
            self._reward_kill(killer, victim, alive=killer.alive)
        logger.info("player %s died at tick %d (%s)", victim.player_id, self.tick_count, victim.info)

    def _reward_kill(self, killer: _Player, victim: _Player, alive: bool) -> None:
        """Credit ``killer``; it gets life and the victim's ammo only if it is still alive."""
        victim.info = f"killed by {killer.player_id}"
        killer.n_kill += 1
        if alive:
            killer.life = min(self.config.max_life, killer.life + self.config.kill_life_bonus)
            killer.ammo = min(self.config.max_ammo, killer.ammo + victim.loot)
            killer.info = f"you killed {victim.player_id}"
        victim.loot = 0
        self._info = f"{killer.player_id} killed {victim.player_id}"

    def _update_ranks(self) -> None:
        if self.config.mode is not Mode.COMBAT:
            return
        for p in self._players.values():
            p.score = 100 * p.n_kill + 10 * p.n_hit
        scores = sorted((p.score for p in self._players.values()), reverse=True)
        for p in self._players.values():
            p.rank = scores.index(p.score) + 1  # standard competition ranking (ties share a rank)

    def _check_winner(self) -> None:
        if self.config.mode is not Mode.COMBAT or self.config.respawn or self._winner is not None:
            return
        if len(self._players) < 2:
            return
        alive = [p for p in self._players.values() if p.alive]
        if len(alive) == 1:
            self._winner = alive[0].player_id
            alive[0].info = "you win"
            self._info = f"{self._winner} wins"
            logger.info("player %s wins arena %s", self._winner, self.config.name)

    # ------------------------------------------------------------------ state
    def player_state(self, player_id: str) -> dict[str, Any]:
        """Fresh JSON-serialisable player state dict (keys read by pytactx). KeyError if unknown."""
        p = self._players[player_id]
        d = self._ray(p)[0] if p.alive else 0
        return {
            "clientId": p.player_id,
            "playerId": p.player_id,
            "robotId": "_",
            "team": 0,
            "profile": 0,
            "weapon": p.weapon,
            "dtCreated": p.created_tick,
            "x": p.x,
            "y": p.y,
            "vx": p.vx,
            "vy": p.vy,
            "dir": p.dir,
            "ammo": p.ammo,
            "life": p.life,
            "d": d,
            "range": self._range(p) if p.alive else {},
            "lastChecked": p.last_checked,
            "checked": list(p.checked),
            "checkedAt": list(p.checked_at),
            "powerUps": self._power_ups(p),
            "fire": p.fire,
            "led": list(p.led),
            "info": p.info,
            "score": p.score,
            "rank": p.rank,
            "nFire": p.n_fire,
            "nHit": p.n_hit,
            "nCollision": p.n_collision,
            "nMove": p.n_move,
            "nKill": p.n_kill,
            "nExe": p.n_exe,
            "nDeath": p.n_death,
        }

    def _power_ups(self, p: _Player) -> dict[str, list[Any]]:
        """pytactx format ``{name: [value, duration, begin, operator]}``; only the spawn shield exists."""
        remaining = p.protected_until - self.tick_count
        if not p.alive or remaining <= 0:
            return {}
        return {"shield": [1, remaining, p.protected_until - self.config.spawn_protection_ticks, "="]}

    def _range(self, viewer: _Player) -> dict[str, dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        for other in self._players.values():
            if other is viewer or not other.alive:
                continue
            dist = math.hypot(other.x - viewer.x, other.y - viewer.y)
            if dist > self.config.view_range:
                continue
            seen[other.player_id] = {
                "x": other.x,
                "y": other.y,
                "dir": other.dir,
                "life": other.life,
                "ammo": other.ammo,
                "d": round(dist),
                "fire": other.fire,
                "led": list(other.led),
                "team": 0,
                "profile": 0,
            }
        return seen

    def arena_state(self) -> dict[str, Any]:
        """Fresh JSON-serialisable arena state dict."""
        return {
            "players": list(self._players),
            "robots": [],
            "map": [list(row) for row in self._grid],
            "checkpoints": self.checkpoints,
            "info": self._info,
            "gridColumns": self.config.columns,
            "gridRows": self.config.rows,
            "pause": self._paused,
            "mode": self.config.mode.value,
            "tick": self.tick_count,
        }
