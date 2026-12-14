"""Start one or several combat bots (battle royale) against a pytactx-compatible arena.

Examples::

    python run_pytactx_bot.py --id Guard --patrol 5,2 2,5
    python run_pytactx_bot.py --id Stephen --count 3          # Stephen-1..3 in subprocesses, friends of each other
    python run_pytactx_bot.py --id Helper --assist Stephen-1 --env other.env

Connection settings come from ``--env`` (default ``.env`` at the repository root) and the environment
(see :class:`config.Settings`).
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from src.utils.os_utils import utf8_console

_log = logging.getLogger("run_pytactx_bot")
_STOP_TIMEOUT = 5.0


def _coord(text: str) -> tuple[int, int]:
    try:
        x, y = (int(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected X,Y (two integers), got {text!r}") from None
    if x < 0 or y < 0:
        raise argparse.ArgumentTypeError(f"coordinates must be positive, got {text!r}")
    return x, y


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected an integer >= 1, got {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run combat bots (last one standing) on a pytactx arena.")
    parser.add_argument("--id", help="player name (default: ROBOTID from the settings); with --count, the prefix")
    parser.add_argument("--count", type=_positive, default=1,
                        help="start N bots named ID-1..ID-N in subprocesses; they are friends of each other")
    parser.add_argument("--friends", nargs="*", default=[], metavar="NAME", help="players never to shoot")
    parser.add_argument("--assist", metavar="NAME", help="friend to follow (ASSIST state)")
    parser.add_argument("--patrol", nargs="*", type=_coord, default=[], metavar="X,Y",
                        help="patrol waypoints (default: random reachable tiles)")
    parser.add_argument("--model", type=Path, default=None,
                        help="decision model (default models/decision.joblib; heuristic if the file is missing)")
    parser.add_argument("--env", type=Path, default=None, help="settings file (default: .env at the repo root)")
    parser.add_argument("--seed", type=int, default=None, help="seed of the random patrol")
    parser.add_argument("--max-updates", type=_positive, default=None, help="stop after N updates")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="-v: INFO, -vv: DEBUG")
    return parser


def _child_command(args: argparse.Namespace, bot_id: str, friends: Sequence[str]) -> list[str]:
    """Command line of one child bot (no shell involved: arguments are passed as a list)."""
    cmd = [sys.executable, str(Path(__file__).resolve()), "--id", bot_id]
    if friends:
        cmd += ["--friends", *friends]
    if args.assist:
        cmd += ["--assist", args.assist]
    if args.patrol:
        cmd += ["--patrol", *(f"{x},{y}" for x, y in args.patrol)]
    for flag, value in (("--model", args.model), ("--env", args.env), ("--max-updates", args.max_updates)):
        if value is not None:
            cmd += [flag, str(value)]
    if args.seed is not None:
        cmd += ["--seed", str(args.seed + int(bot_id.rsplit("-", 1)[-1]))]
    if args.verbose:
        cmd.append("-" + "v" * args.verbose)
    return cmd


def run_many(args: argparse.Namespace) -> int:
    """Start ``args.count`` bots in subprocesses and wait for them; Ctrl+C stops them all."""
    from config import Settings

    prefix = args.id or Settings.from_env(args.env).robot_id
    ids = [f"{prefix}-{i}" for i in range(1, args.count + 1)]
    processes: list[subprocess.Popen[bytes]] = []
    try:
        for bot_id in ids:
            friends = sorted({*args.friends, *(other for other in ids if other != bot_id)})
            processes.append(subprocess.Popen(_child_command(args, bot_id, friends)))
            _log.info("started %s (pid %s)", bot_id, processes[-1].pid)
        return max((p.wait() for p in processes), default=0)
    except KeyboardInterrupt:
        _log.info("stopping %d bots", len(processes))
        return 130
    finally:
        for p in processes:
            if p.poll() is None:
                p.terminate()
        for p in processes:
            try:
                p.wait(timeout=_STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                _log.warning("pid %s did not stop, killing it", p.pid)
                p.kill()
                p.wait()


def run_one(args: argparse.Namespace) -> int:
    """Run one bot in this process until it dies, is disconnected or Ctrl+C."""
    from config import Settings
    from src.bot_de_combat.Guard import DEFAULT_MODEL_PATH, FighterAgent

    settings = Settings.from_env(args.env, robot_id=args.id)
    bot = FighterAgent(
        settings=settings,
        friends=args.friends,
        waypoints=args.patrol,
        assist=args.assist,
        model_path=args.model or DEFAULT_MODEL_PATH,
        seed=args.seed,
    )
    try:
        bot.go(max_updates=args.max_updates)
    except KeyboardInterrupt:
        bot.stop()
    finally:
        bot.disconnect()
    _log.info("%s finished: life=%s kills=%s rank=%s", settings.robot_id, bot.life, bot.nKill, bot.rank)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    utf8_console()
    args = build_parser().parse_args(argv)
    level = logging.WARNING if args.verbose == 0 else logging.INFO if args.verbose == 1 else logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.count > 1:
        return run_many(args)
    return run_one(args)


if __name__ == "__main__":
    sys.exit(main())
