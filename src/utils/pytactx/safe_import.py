"""Import the pytactx client without its import-time side effects.

``pytactx/pyrobotx/client.py`` (upstream submodule, not ours to edit) runs
``os.system("pip install paho-mqtt pillow requests")`` when it is imported: a network install
on every start. Dependencies are already declared in ``requirements.txt``, so we block those
shell commands while pytactx is being imported, and only then.
"""

from __future__ import annotations

import importlib
import logging
import os
import threading
from collections.abc import Callable
from types import ModuleType

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_BLOCKED_PREFIXES = ("pip install", "export LANG=")


def _guarded_system(real: Callable[[str], int]) -> Callable[[str], int]:
    def system(command: str) -> int:
        if command.strip().startswith(_BLOCKED_PREFIXES):
            _log.debug("blocked pytactx import-time command: %s", command)
            return 0
        return real(command)

    return system


def import_pytactx(module: str = "pytactx.agent") -> ModuleType:
    """Import ``module`` (a pytactx module) with its ``pip install`` side effect disabled."""
    with _lock:
        real = os.system
        os.system = _guarded_system(real)
        try:
            return importlib.import_module(module)
        finally:
            os.system = real
