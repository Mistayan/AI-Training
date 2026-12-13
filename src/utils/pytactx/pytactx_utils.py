"""Small helpers around :class:`pytactx.agent.Agent` and the arena state dicts.

Never import ``pytactx.env`` here: it prompts for credentials at import time.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from src.utils.algo.ISolver import City
from src.utils.pytactx.orientation import Orientation

__all__ = [
    "UnknownCityError",
    "WrongArenaRunnerException",
    "cities_from_game_dict",
    "get_city_tuple",
    "get_logging_level",
    "get_orientation_form_coord_deltas",
    "wait_connection",
]

_log = logging.getLogger(__name__)

_LOGGING_LEVELS: dict[int, int] = {
    0: logging.CRITICAL,  # "no log": only fatal errors
    1: logging.ERROR,
    2: logging.WARNING,
    3: logging.INFO,
    4: logging.DEBUG,
}


class WrongArenaRunnerException(Exception):
    """The arena does not fit the bot (e.g. a race bot in an arena without checkpoints)."""


class UnknownCityError(KeyError):
    """No city has the requested name."""


class _Updatable(Protocol):
    game: dict[str, Any]

    def update(self, enableSleep: bool = ...) -> None: ...


def get_logging_level(verbosity: int) -> int:
    """Map the pytactx ``VERBOSITY`` (0 = silent … 4 = debug) to a :mod:`logging` level.

    :raises ValueError: if ``verbosity`` is not in ``0..4``.
    """
    try:
        return _LOGGING_LEVELS[verbosity]
    except KeyError:
        raise ValueError(f"VERBOSITY must be between 0 and 4, got {verbosity!r}") from None


def get_city_tuple(name: str, cities: Sequence[City]) -> City:
    """Return the city called ``name``.

    :raises UnknownCityError: if no city has this name.
    """
    for city in cities:
        if city[0] == name:
            return city
    raise UnknownCityError(f"unknown city {name!r} (known: {[c[0] for c in cities]})")


def wait_connection(robot: _Updatable, retries: int = 45, delay: float = 0.8) -> None:
    """Call ``robot.update()`` until the arena has sent its state (``robot.game`` is filled).

    :raises TimeoutError: if the arena state did not arrive after ``retries`` attempts.
    """
    for attempt in range(retries):
        if robot.game:
            return
        _log.warning("No arena state yet, retrying (%d/%d)", attempt + 1, retries)
        robot.update()
        time.sleep(delay)
    if not robot.game:
        raise TimeoutError(f"no arena state received after {retries} attempts")


def cities_from_game_dict(game_dict: Mapping[str, Any], first_is_last: bool = False) -> list[City]:
    """Checkpoints of an arena state dict as ``[(name, x, y), ...]``, in the arena order (START first).

    Example ``game_dict``::

        {"checkpoints": {"START": {"x": 19, "y": 17, "i": 0}, "1": {"x": 20, "y": 5, "i": 1}, ...}, ...}

    To close the loop back to START, use the solver's ``back_to_start=True`` instead of repeating START here.

    :param first_is_last: move the first checkpoint (START) to the end of the list.
    :returns: an empty list when the arena has no checkpoints (combat mode).
    """
    checkpoints: Mapping[str, Mapping[str, Any]] = game_dict.get("checkpoints") or {}
    ordered = sorted(checkpoints.items(), key=lambda item: int(item[1].get("i", 0)))
    cities = [(name, int(cp["x"]), int(cp["y"])) for name, cp in ordered]
    if first_is_last and cities:
        cities.append(cities.pop(0))
    _log.debug("checkpoints: %s", cities)
    return cities


def get_orientation_form_coord_deltas(x: int, y: int, wanted_x: int, wanted_y: int) -> Orientation:
    """Direction to face to go from ``(x, y)`` towards ``(wanted_x, wanted_y)`` (closest of the 4 directions).

    :raises ValueError: if both points are the same.
    """
    return Orientation.from_delta(wanted_x - x, wanted_y - y)
