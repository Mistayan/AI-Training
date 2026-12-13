"""MQTT adapter around :class:`arena.engine.Arena`, speaking the pytactx / jusdeliens "ludx" protocol.

Topics (see docs/CONTRACTS.md, section 5)::

    ludx/clients/request/{arena}/{playerId}   client -> arena   request dict
    ludx/server/request/{arena}               client -> arena   arena rule requests (logged, ignored)
    ludx/clients/state/{arena}/{playerId}     arena -> client   player state
    ludx/server/state/{arena}                 arena -> all      arena state

Threading: paho callbacks run on paho's network thread, the simulation runs on a tick thread;
every access to the :class:`Arena` goes through :attr:`ArenaServer.lock`.
"""

from __future__ import annotations

import json
import logging
import random
import string
import threading
import time
from collections.abc import Iterable
from typing import Any, TextIO

import paho.mqtt.client as mqtt

from arena.dummies import DummyBot
from arena.engine import Arena, ArenaFullError, is_valid_id

logger = logging.getLogger(__name__)

MAX_PAYLOAD_BYTES = 64 * 1024
_DIR_CHARS = ">^<v"


def player_request_topic(arena: str, player_id: str = "+") -> str:
    return f"ludx/clients/request/{arena}/{player_id}"


def player_state_topic(arena: str, player_id: str) -> str:
    return f"ludx/clients/state/{arena}/{player_id}"


def arena_state_topic(arena: str) -> str:
    return f"ludx/server/state/{arena}"


def arena_request_topic(arena: str) -> str:
    return f"ludx/server/request/{arena}"


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def decode_request(payload: bytes) -> dict[str, Any] | None:
    """Decode an untrusted request payload. Returns None (normal outcome) unless it is a JSON object ≤ 64 KiB."""
    if len(payload) > MAX_PAYLOAD_BYTES:
        return None
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def render_ascii(arena: Arena) -> str:
    """ASCII view of the arena: ``#`` wall, ``.`` free, checkpoints ``S``/digits, players ``A``, ``B``, ...

    The caller must hold the server lock if the arena is shared.
    """
    grid = [["#" if cell else "." for cell in row] for row in arena.grid]
    for name, cp in arena.checkpoints.items():
        grid[cp["y"]][cp["x"]] = "S" if name == "START" else (name[-1] if name.isdigit() else "*")
    legend = []
    for i, pid in enumerate(arena.players()):
        st = arena.player_state(pid)
        label = string.ascii_uppercase[i] if i < 26 else "@"
        if st["life"] > 0:
            grid[st["y"]][st["x"]] = label
        legend.append(
            f"{label}={pid}({st['x']},{st['y']}{_DIR_CHARS[st['dir']]} life={st['life']} ammo={st['ammo']}"
            f" score={st['score']})"
        )
    header = f"tick {arena.tick_count} [{arena.config.mode.value}] {arena.arena_state()['info']}"
    return "\n".join([header, *("".join(row) for row in grid), *legend, ""])


class _RateLimiter:
    """Thread-safe fixed one-second window counter per key."""

    def __init__(self, max_per_second: int) -> None:
        self.max_per_second = max_per_second
        self._windows: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float) -> bool:
        with self._lock:
            start, count = self._windows.get(key, (now, 0))
            if now - start >= 1.0:
                start, count = now, 0
            count += 1
            self._windows[key] = (start, count)
            return count <= self.max_per_second

    def forget(self, key: str) -> None:
        with self._lock:
            self._windows.pop(key, None)

    def prune(self, now: float) -> None:
        """Drop expired windows (keeps memory bounded when many ids are used)."""
        with self._lock:
            for key in [k for k, (start, _) in self._windows.items() if now - start >= 1.0]:
                del self._windows[key]


class ArenaServer:
    """Runs an :class:`Arena` behind an MQTT broker (see the module docstring).

    Keyword-only extras: ``idle_timeout`` (s without any request before a player is removed),
    ``max_requests_per_second`` (per player, extra requests are dropped), ``dummies`` (server-driven
    :class:`~arena.dummies.DummyBot` opponents), ``render_every`` / ``render_stream`` (ASCII view every N
    ticks, 0 = off).
    """

    def __init__(
        self,
        arena: Arena,
        host: str = "127.0.0.1",
        port: int = 1883,
        username: str | None = None,
        password: str | None = None,
        *,
        idle_timeout: float = 30.0,
        max_requests_per_second: int = 50,
        dummies: Iterable[DummyBot] = (),
        render_every: int = 0,
        render_stream: TextIO | None = None,
        connect_timeout: float = 10.0,
    ) -> None:
        self.arena = arena
        self.host = host
        self.port = port
        self.idle_timeout = idle_timeout
        self.connect_timeout = connect_timeout
        self.render_every = render_every
        self.render_stream = render_stream
        self.lock = threading.RLock()
        self.name = arena.config.name
        self.client_id = f"arena-{self.name}-{random.randrange(16**8):08x}"
        self._dummies: dict[str, DummyBot] = {d.player_id: d for d in dummies}
        self._rate = _RateLimiter(max_requests_per_second)
        self._last_seen: dict[str, float] = {}
        self._connected = threading.Event()
        self._stop = threading.Event()
        self._tick_thread: threading.Thread | None = None
        self._started = False
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id)
        if username is not None:
            self._client.username_pw_set(username, password)
        self._client.reconnect_delay_set(min_delay=1, max_delay=10)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message

    # ------------------------------------------------------------------ lifecycle
    @property
    def connected(self) -> bool:
        """True while connected to the broker."""
        return self._connected.is_set()

    def start(self) -> None:
        """Connect to the broker (paho network thread), subscribe and start the tick thread.

        RuntimeError if already started or if the broker is not reachable within ``connect_timeout`` s.
        """
        if self._started:
            raise RuntimeError("server already started")
        with self.lock:
            for dummy_id in self._dummies:
                try:
                    self.arena.add_player(dummy_id)
                except (ArenaFullError, ValueError) as exc:
                    logger.warning("cannot add dummy %s: %s", dummy_id, exc)
        self._stop.clear()
        self._client.connect_async(self.host, self.port, keepalive=30)
        self._client.loop_start()
        if not self._connected.wait(self.connect_timeout):
            self._client.loop_stop()
            raise RuntimeError(f"cannot connect to MQTT broker {self.host}:{self.port}")
        self._started = True
        self._tick_thread = threading.Thread(target=self._tick_loop, name=f"arena-tick-{self.name}", daemon=True)
        self._tick_thread.start()
        logger.info(
            "arena %s (%s, %sx%s) running on %s:%s, tick %.3f s",
            self.name,
            self.arena.config.mode.value,
            self.arena.config.columns,
            self.arena.config.rows,
            self.host,
            self.port,
            self.arena.config.tick_seconds,
        )

    def stop(self) -> None:
        """Stop the tick thread and disconnect (idempotent)."""
        self._stop.set()
        if self._tick_thread is not None:
            self._tick_thread.join(5.0)
            self._tick_thread = None
        if self._started:
            self._client.disconnect()
            self._client.loop_stop()
            self._started = False
            logger.info("arena %s stopped", self.name)

    def run_forever(self) -> None:
        """start() then block until KeyboardInterrupt or stop() from another thread."""
        self.start()
        try:
            while not self._stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            logger.info("interrupted")
        finally:
            self.stop()

    def __enter__(self) -> ArenaServer:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # ------------------------------------------------------------------ MQTT callbacks (network thread)
    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any) -> None:
        if reason_code.is_failure:
            logger.error("broker refused the connection: %s", reason_code)
            return
        client.subscribe([(player_request_topic(self.name), 0), (arena_request_topic(self.name), 0)])
        logger.info("connected to broker %s:%s as %s", self.host, self.port, self.client_id)

    def _on_subscribe(self, client: mqtt.Client, userdata: Any, mid: int, reason_codes: Any, properties: Any) -> None:
        if any(rc.is_failure for rc in reason_codes):
            logger.error("broker refused the subscriptions: %s", reason_codes)
            return
        self._connected.set()  # ready only once subscribed: no request is lost right after start()

    def _on_disconnect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any) -> None:
        self._connected.clear()
        if not self._stop.is_set():
            logger.warning("disconnected from broker (%s), reconnecting", reason_code)

    def _on_message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage) -> None:
        try:
            self.handle_message(message.topic, message.payload)
        except Exception:  # never let a bad message kill paho's network thread
            logger.exception("error while handling a message on %s", message.topic[:120])

    def handle_message(self, topic: str, payload: bytes) -> None:
        """Validate and dispatch one incoming MQTT message (public for tests)."""
        now = time.monotonic()
        if topic == arena_request_topic(self.name):
            if not self._rate.allow("\0server", now):
                return
            request = decode_request(payload)
            keys = sorted(request)[:10] if request is not None else None
            logger.info("arena rule request ignored (keys: %s)", keys)
            return
        player_id = topic.rsplit("/", 1)[-1]
        if not is_valid_id(player_id):
            logger.debug("request with invalid player id %r ignored", player_id[:40])
            return
        if player_id in self._dummies:
            logger.debug("request for dummy %s ignored", player_id)
            return
        if not self._rate.allow(player_id, now):
            logger.debug("player %s exceeds %s requests/s, request dropped", player_id, self._rate.max_per_second)
            return
        if len(payload) > MAX_PAYLOAD_BYTES:
            logger.warning("player %s: payload of %d bytes over the 64 KiB limit dropped", player_id, len(payload))
            return
        request = decode_request(payload)
        if request is None:
            logger.debug("player %s: payload is not a JSON object, ignored", player_id)
            return
        with self.lock:
            self.arena.handle_request(player_id, request)
            if self.arena.has_player(player_id):
                self._last_seen[player_id] = now

    # ------------------------------------------------------------------ tick thread
    def _tick_loop(self) -> None:
        period = self.arena.config.tick_seconds
        next_at = time.monotonic() + period
        while not self._stop.is_set():
            delay = next_at - time.monotonic()
            if delay > 0 and self._stop.wait(delay):
                break
            try:
                self._tick_once()
            except Exception:  # keep ticking whatever happens
                logger.exception("error during arena tick")
            next_at += period
            now = time.monotonic()
            if next_at < now - period:  # fell more than one tick behind: drop the backlog
                logger.debug("tick loop late by %.3f s, skipping", now - next_at)
                next_at = now

    def _tick_once(self) -> None:
        now = time.monotonic()
        with self.lock:
            for dummy in self._dummies.values():
                if self.arena.has_player(dummy.player_id):
                    self.arena.handle_request(dummy.player_id, dummy.decide(self.arena))
            self.arena.tick()
            self._expire_idle(now)
            self._rate.prune(now)
            arena_payload = _dumps(self.arena.arena_state())
            player_payloads = [
                (pid, _dumps(self.arena.player_state(pid))) for pid in self.arena.players() if pid not in self._dummies
            ]
            frame = None
            if self.render_every > 0 and self.arena.tick_count % self.render_every == 0:
                frame = render_ascii(self.arena)
        if not self._connected.is_set():
            return
        self._client.publish(arena_state_topic(self.name), arena_payload, qos=0)
        for pid, payload in player_payloads:
            self._client.publish(player_state_topic(self.name, pid), payload, qos=0)
        if frame is not None and self.render_stream is not None:
            self.render_stream.write(frame)
            self.render_stream.flush()

    def _expire_idle(self, now: float) -> None:
        for pid in self.arena.players():
            if pid in self._dummies:
                continue
            seen = self._last_seen.setdefault(pid, now)  # players added directly to the engine
            if now - seen > self.idle_timeout:
                self.arena.remove_player(pid)
                self._last_seen.pop(pid, None)
                self._rate.forget(pid)
                logger.info("player %s removed after %.0f s without requests", pid, self.idle_timeout)
        for pid in [p for p in self._last_seen if not self.arena.has_player(p)]:
            del self._last_seen[pid]
