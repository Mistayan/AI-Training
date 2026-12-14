"""Project-wide configuration.

Nothing here prompts the user or reads the network at import time: settings are read
explicitly with :meth:`Settings.from_env`, so modules stay importable in tests.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

base_dir: Path = Path(__file__).resolve().parent
"""Repository root, whatever the current working directory is."""


class ConfigError(ValueError):
    """Raised when required settings are missing or invalid."""


_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
"""Valid player and arena names: they become MQTT topic levels, so no '/', '+', '#' or spaces."""

_ENV_KEYS: dict[str, str] = {
    "robot_id": "ROBOTID",
    "arena": "ARENA",
    "username": "USERNAME",
    "password": "PASSWORD",
    "broker_address": "BROKERADDRESS",
    "broker_port": "BROKERPORT",
    "verbosity": "VERBOSITY",
}


@dataclass(frozen=True, slots=True)
class Settings:
    """Connection settings of one agent (see the README for the `.env` format)."""

    robot_id: str
    arena: str
    username: str
    password: str
    broker_address: str
    broker_port: int = 1883
    verbosity: int = 3

    def __post_init__(self) -> None:
        if not _ID_RE.fullmatch(self.robot_id):
            raise ConfigError(f"ROBOTID must be 1 to 32 letters, digits, '_' or '-', got {self.robot_id!r}")
        if not _ID_RE.fullmatch(self.arena):
            raise ConfigError(f"ARENA must be 1 to 32 letters, digits, '_' or '-', got {self.arena!r}")
        if not 0 < self.broker_port < 65536:
            raise ConfigError(f"BROKERPORT out of range: {self.broker_port}")
        if not 0 <= self.verbosity <= 4:
            raise ConfigError(f"VERBOSITY must be between 0 and 4, got {self.verbosity}")

    @classmethod
    def from_env(cls, path: str | os.PathLike[str] | None = None, **overrides: Any) -> Settings:
        """Read settings from a `.env` file, then the process environment, then ``overrides``.

        Later sources win. Raises :class:`ConfigError` listing every missing key.
        """
        env_file = Path(path) if path is not None else base_dir / ".env"
        values: dict[str, Any] = {}
        file_values = dotenv_values(env_file) if env_file.is_file() else {}
        for field, key in _ENV_KEYS.items():
            raw = os.environ.get(key, file_values.get(key))
            if raw is not None and raw != "":
                values[field] = raw
        values.update({k: v for k, v in overrides.items() if v is not None})

        unknown = set(values) - set(_ENV_KEYS)
        if unknown:
            raise ConfigError(f"Unknown settings: {sorted(unknown)}")
        missing = [_ENV_KEYS[f] for f in ("robot_id", "arena", "username", "password", "broker_address")
                   if f not in values]
        if missing:
            raise ConfigError(f"Missing settings (set them in .env or the environment): {missing}")
        try:
            for int_field in ("broker_port", "verbosity"):
                if int_field in values:
                    values[int_field] = int(values[int_field])
        except ValueError as exc:
            raise ConfigError(f"BROKERPORT and VERBOSITY must be integers: {exc}") from exc
        return cls(**values)

    def with_robot_id(self, robot_id: str) -> Settings:
        return replace(self, robot_id=robot_id)


def FACTORS(grid_size: int) -> dict[str, float]:
    """Weights of the fear-factor heuristic (lower PENALTY values increase the factor)."""
    return {
        "DIST_PENALTY": 0.73,
        "LIFE_PENALTY": 18,
        "AMMO_PENALTY": 1.5,
        "MAP_MAX_DISTANCE": (grid_size**2 + grid_size**2) ** 0.5,
    }
