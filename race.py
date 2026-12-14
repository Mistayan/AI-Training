"""Run the race bot: visit every checkpoint of the arena, then go back to START.

Examples::

    python race.py                          # settings from .env / environment, best solver for the size
    python race.py --id Runner-1 --solver christofides --env other.env
    python -m arena --embedded-broker --mode race --checkpoints 8 --walls 0.2   # a local arena to race in
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

import coloredlogs

from config import ConfigError, Settings
from src.bot_de_course.state_machine_config import TurnMode, build_state_machine
from src.utils.algo.ISolver import ISolver
from src.utils.os_utils import utf8_console
from src.utils.pytactx.pytactx_utils import get_logging_level

_log = logging.getLogger("race")

SOLVERS: tuple[str, ...] = ("auto", "held-karp", "branch-and-bound", "bruteforce", "hamiltonian", "christofides")


def solver_class(name: str) -> type[ISolver] | None:
    """TSP solver class for a ``--solver`` name; None for ``auto`` (best solver for the instance size).

    :raises ValueError: on an unknown name.
    """
    if name == "auto":
        return None
    if name == "held-karp":
        from src.utils.algo.tsp.held_karp import HeldKarpSolver

        return HeldKarpSolver
    if name == "branch-and-bound":
        from src.utils.algo.tsp.optimized_bruteforce import BranchAndBoundSolver

        return BranchAndBoundSolver
    if name == "bruteforce":
        from src.utils.algo.tsp.bruteforce import BruteForceSolver

        return BruteForceSolver
    if name == "hamiltonian":
        from src.utils.algo.tsp.tsp_hamilton import HamiltonianSolver

        return HamiltonianSolver
    if name == "christofides":
        from src.utils.algo.tsp.Graph_resolver import ChristofidesSolver

        return ChristofidesSolver
    raise ValueError(f"unknown solver {name!r}, expected one of {SOLVERS}")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Race bot: visit every checkpoint, then go back to START.")
    parser.add_argument("--solver", choices=SOLVERS, default="auto",
                        help="TSP solver for the checkpoint order (default: auto = exact Held-Karp up to 13 "
                             "checkpoints, nearest neighbour + 2-opt/Or-opt beyond)")
    parser.add_argument("--id", dest="robot_id", default=None, help="player name (overrides ROBOTID)")
    parser.add_argument("--env", dest="env_path", default=None, metavar="PATH",
                        help="settings file (default: .env at the repository root; environment variables win)")
    parser.add_argument("--turn-mode", choices=[m.value for m in TurnMode], default=TurnMode.COMBINED.value,
                        help="how to turn between straight legs (default: combined = turn and move together)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the process exit code (0 when the race was finished)."""
    utf8_console()
    args = parse_args(argv)
    try:
        settings = Settings.from_env(args.env_path, robot_id=args.robot_id)
    except ConfigError as exc:
        logging.basicConfig()
        _log.error("%s", exc)
        return 2
    coloredlogs.install(level=get_logging_level(settings.verbosity))
    # Imported here: importing pytactx runs `pip install ...` (pyrobotx/client.py), keep `--help` free of it.
    from src.bot_de_course.smart_runner import SmartRunner

    agent = SmartRunner(settings=settings, solver=solver_class(args.solver), turn_mode=TurnMode(args.turn_mode))
    agent.set_state_machine(build_state_machine())
    try:
        agent.go()
    except KeyboardInterrupt:
        _log.info("interrupted")
    finally:
        agent.disconnect()
    if agent.rank > 0:
        _log.info("race finished: rank %s, score %s", agent.rank, agent.score)
        return 0
    _log.warning("race not finished (checked %s)", agent.checked)
    return 1


if __name__ == "__main__":
    sys.exit(main())
