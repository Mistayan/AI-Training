"""Fixtures for the arena integration tests: one embedded broker per session, servers per test."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from arena.broker import EmbeddedBroker  # noqa: E402
from arena.engine import Arena, ArenaConfig  # noqa: E402
from arena.server import ArenaServer  # noqa: E402

HOST = "127.0.0.1"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def broker() -> Iterator[EmbeddedBroker]:
    b = EmbeddedBroker(HOST, _free_port())
    b.start(timeout=10.0)
    yield b
    b.stop()


@pytest.fixture
def make_server(broker: EmbeddedBroker) -> Iterator[Callable[..., ArenaServer]]:
    """Factory: ``make_server(config_overrides..., server_kwargs={...})`` → started server on a unique arena."""
    servers: list[ArenaServer] = []

    def factory(server_kwargs: dict[str, Any] | None = None, **config: Any) -> ArenaServer:
        config.setdefault("name", f"t{uuid.uuid4().hex[:10]}")
        config.setdefault("tick_seconds", 0.05)
        config.setdefault("seed", 7)
        arena = Arena(ArenaConfig(**config))
        server = ArenaServer(arena, broker.host, broker.port, **(server_kwargs or {}))
        servers.append(server)
        return server

    yield factory
    for s in servers:
        s.stop()


class Collector:
    """Raw paho client recording decoded JSON messages per topic."""

    def __init__(self, broker: EmbeddedBroker, *topics: str) -> None:
        self.messages: dict[str, list[Any]] = {}
        self._cond = threading.Condition()
        self._subscribed = threading.Event()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"collector-{uuid.uuid4().hex[:8]}")
        self.client.username_pw_set("someone", "secret")
        self._topics = topics
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = lambda *a: self._subscribed.set()
        self.client.on_message = self._on_message
        self.client.connect(broker.host, broker.port)
        self.client.loop_start()
        assert self._subscribed.wait(5), "collector could not subscribe"

    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Any, rc: Any, props: Any) -> None:
        assert not rc.is_failure
        client.subscribe([(t, 0) for t in self._topics])

    def _on_message(self, client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage) -> None:
        with self._cond:
            self.messages.setdefault(msg.topic, []).append(json.loads(msg.payload))
            self._cond.notify_all()

    def publish(self, topic: str, payload: bytes | str | dict[str, Any]) -> None:
        if isinstance(payload, dict):
            payload = json.dumps(payload)
        self.client.publish(topic, payload).wait_for_publish(5)

    def wait_for(self, topic: str, predicate: Callable[[Any], bool], timeout: float = 5.0) -> Any:
        """Wait for a message on ``topic`` satisfying ``predicate``; return it (AssertionError on timeout)."""
        deadline = time.monotonic() + timeout
        seen = 0
        with self._cond:
            while True:
                msgs = self.messages.get(topic, [])
                for m in msgs[seen:]:
                    if predicate(m):
                        return m
                seen = len(msgs)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    last = msgs[-1] if msgs else None
                    raise AssertionError(f"no matching message on {topic} within {timeout} s (last: {last!r:.300})")
                self._cond.wait(remaining)

    def close(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()


@pytest.fixture
def collector(broker: EmbeddedBroker) -> Iterator[Callable[..., Collector]]:
    made: list[Collector] = []

    def factory(*topics: str) -> Collector:
        c = Collector(broker, *topics)
        made.append(c)
        return c

    yield factory
    for c in made:
        c.close()
