"""Embedded MQTT broker (amqtt) running in a background thread, for local play and tests.

The broker accepts every client, with or without username/password: pytactx always sends
credentials, and amqtt's ``AnonymousAuthPlugin`` with ``allow_anonymous`` accepts them as well.
It binds ``127.0.0.1`` by default; only bind another address on a trusted network.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import threading
import time
from types import TracebackType
from typing import Any

logger = logging.getLogger(__name__)

_NOISY_LOGGERS = ("amqtt", "transitions")


def _silence_amqtt() -> None:
    for name in _NOISY_LOGGERS:
        lg = logging.getLogger(name)
        if lg.level == logging.NOTSET or lg.level < logging.WARNING:
            lg.setLevel(logging.WARNING)


def broker_config(host: str, port: int) -> dict[str, Any]:
    """amqtt broker configuration: one TCP listener, anonymous auth (credentials accepted and ignored)."""
    return {
        "listeners": {"default": {"type": "tcp", "bind": f"{host}:{port}"}},
        "timeout_disconnect_delay": 0,
        "plugins": {
            "amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True},
        },
    }


def mqtt_ping(host: str, port: int, timeout: float = 0.5) -> bool:
    """True if an MQTT broker at ``host:port`` answers a CONNECT with a successful CONNACK.

    A raw MQTT 3.1.1 handshake (CONNECT, CONNACK, DISCONNECT) is used instead of a bare TCP connect so the
    broker does not log an error about a client that sent no data.
    """
    client_id = b"arena-probe"
    variable = b"\x00\x04MQTT\x04\x02\x00\x0a" + len(client_id).to_bytes(2, "big") + client_id
    connect = bytes((0x10, len(variable))) + variable
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(connect)
            connack = b""
            while len(connack) < 4:
                chunk = sock.recv(4 - len(connack))
                if not chunk:
                    return False
                connack += chunk
            sock.sendall(b"\xe0\x00")
            return connack[0] == 0x20 and connack[3] == 0
    except OSError:
        return False


class EmbeddedBroker:
    """amqtt broker in a daemon thread with its own asyncio event loop. Accepts any username/password."""

    def __init__(self, host: str = "127.0.0.1", port: int = 1883) -> None:
        self.host = host
        self.port = port
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None

    @property
    def running(self) -> bool:
        """True while the broker thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    def start(self, timeout: float = 5.0) -> None:
        """Start the broker and wait until its port accepts connections.

        RuntimeError if it is already running, fails to start, or the port is not reachable in ``timeout`` s.
        """
        if self.running:
            raise RuntimeError("broker already running")
        _silence_amqtt()
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, name=f"amqtt-{self.port}", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + timeout
        self._ready.wait(timeout)
        connect_host = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        while time.monotonic() < deadline:
            if self._error is not None:
                break
            if not self.running:
                break
            if mqtt_ping(connect_host, self.port):
                logger.info("embedded MQTT broker listening on %s:%s", self.host, self.port)
                return
            time.sleep(0.05)
        self.stop()
        raise RuntimeError(f"embedded broker failed to start on {self.host}:{self.port}: {self._error!r}")

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:  # reported to start() through self._error
            self._error = exc
            logger.debug("embedded broker crashed", exc_info=True)
        finally:
            self._ready.set()
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()
                self._loop = None

    async def _serve(self) -> None:
        from amqtt.broker import Broker  # imported lazily: heavy, and keeps import-time side effects out

        self._stop_event = asyncio.Event()
        broker = Broker(broker_config(self.host, self.port))
        await broker.start()
        self._ready.set()
        try:
            await self._stop_event.wait()
        finally:
            await broker.shutdown()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the broker and join its thread (no-op if not running)."""
        thread, loop, stop_event = self._thread, self._loop, self._stop_event
        if thread is None:
            return
        if loop is not None and stop_event is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):  # loop closed in between
                loop.call_soon_threadsafe(stop_event.set)
        thread.join(timeout)
        if thread.is_alive():
            logger.warning("embedded broker thread did not stop within %.1f s", timeout)
        else:
            logger.info("embedded MQTT broker stopped")
        self._thread = None
        self._stop_event = None

    def __enter__(self) -> EmbeddedBroker:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()
