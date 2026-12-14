"""CLI of the virtual arena: ``python -m arena --help``."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from arena.broker import EmbeddedBroker
from arena.dummies import DummyBot
from arena.engine import Arena, ArenaConfig, Mode
from arena.server import ArenaServer

logger = logging.getLogger("arena")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m arena",
        description="Local virtual arena speaking the pytactx/jusdeliens 'ludx' MQTT protocol. "
        "Needs an MQTT broker (mosquitto, or --embedded-broker).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    g = p.add_argument_group("game")
    g.add_argument("--mode", choices=[m.value for m in Mode], default=Mode.COMBAT.value, help="game mode")
    g.add_argument("--arena", default="arena", help="arena name (the bots' ARENA setting)")
    g.add_argument("--columns", type=int, default=30, help="grid columns")
    g.add_argument("--rows", type=int, default=30, help="grid rows")
    g.add_argument("--checkpoints", type=int, default=10, help="number of checkpoints besides START (race)")
    g.add_argument("--walls", type=float, default=0.0, help="wall density in [0, 0.9]")
    g.add_argument("--seed", type=int, default=None, help="random seed (map, spawns, dummies)")
    g.add_argument("--tick", type=float, default=0.1, help="seconds per tick")
    g.add_argument("--respawn", action="store_true", help="dead players respawn (combat)")
    g.add_argument(
        "--spawn-protection",
        type=int,
        default=50,
        metavar="TICKS",
        help="ticks of invulnerability after (re)spawning, ended by firing; covers the ~3 s a pytactx client "
        "needs to connect",
    )
    g.add_argument("--dummies", type=int, default=0, metavar="N", help="built-in server-driven opponents")
    g.add_argument("--idle-timeout", type=float, default=30.0, help="remove players silent for this many seconds")
    n = p.add_argument_group("network")
    n.add_argument("--host", default="127.0.0.1", help="broker address (or bind address with --embedded-broker)")
    n.add_argument("--port", type=int, default=1883, help="broker port")
    n.add_argument("--embedded-broker", action="store_true", help="run an amqtt broker in-process on --host/--port")
    n.add_argument(
        "--advertise", default=None, metavar="ADDRESS", help="broker address to show to bots (default: --host)"
    )
    n.add_argument("--username", default=None, help="username for the arena's own broker connection")
    n.add_argument("--password", default=None, help="password for the arena's own broker connection")
    o = p.add_argument_group("output")
    o.add_argument(
        "--render",
        nargs="?",
        type=int,
        const=10,
        default=0,
        metavar="N",
        help="print an ASCII view every N ticks (default N: 10)",
    )
    o.add_argument("--gui", action="store_true", help="open the real-time MQTT graphical viewer window")
    o.add_argument("-v", "--verbose", action="count", default=0, help="-v: INFO, -vv: DEBUG")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    level = logging.WARNING if args.verbose == 0 else logging.INFO if args.verbose == 1 else logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = ArenaConfig(
            name=args.arena,
            mode=Mode(args.mode),
            columns=args.columns,
            rows=args.rows,
            n_checkpoints=args.checkpoints,
            wall_density=args.walls,
            seed=args.seed,
            respawn=args.respawn,
            spawn_protection_ticks=args.spawn_protection,
            tick_seconds=args.tick,
        )
        arena = Arena(config)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.dummies < 0:
        print("error: --dummies must be >= 0", file=sys.stderr)
        return 2
    dummies = [
        DummyBot(f"dummy-{i}", seed=None if args.seed is None else args.seed + i) for i in range(1, args.dummies + 1)
    ]
    broker: EmbeddedBroker | None = None
    if args.embedded_broker:
        broker = EmbeddedBroker(args.host, args.port)
        try:
            broker.start()
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    connect_host = "127.0.0.1" if args.host in ("0.0.0.0", "") else args.host
    server = ArenaServer(
        arena,
        connect_host,
        args.port,
        args.username,
        args.password,
        idle_timeout=args.idle_timeout,
        dummies=dummies,
        render_every=args.render,
        render_stream=sys.stdout,
        connect_timeout=30.0,
    )
    print(
        f"Arena '{args.arena}' ({args.mode}) - connect bots with .env: BROKERADDRESS={args.advertise or connect_host} "
        f"BROKERPORT={args.port} ARENA={args.arena} USERNAME=<any> PASSWORD=<any>",
        flush=True,
    )
    try:
        if args.gui:
            from arena.viewer import ViewerSettings, run_viewer

            server.start()
            return run_viewer(
                ViewerSettings(
                    host=connect_host,
                    port=args.port,
                    arena=args.arena,
                    username=args.username,
                    password=args.password,
                    fire_range=config.fire_range,
                    view_range=config.view_range,
                )
            )
        server.run_forever()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if args.gui:
            server.stop()
        if broker is not None:
            broker.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
