from __future__ import annotations

import os
import sys

from src.utils.pytactx import safe_import


def test_pip_install_blocked_and_os_system_restored(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(os, "system", lambda cmd: calls.append(cmd) or 0)
    real = os.system
    for name in [m for m in sys.modules if m == "pytactx.agent" or m.startswith(("pyrobotx", "pytactx.pyrobotx"))]:
        monkeypatch.delitem(sys.modules, name)
    module = safe_import.import_pytactx("pytactx.agent")
    assert hasattr(module, "Agent")
    assert not any(c.startswith("pip install") for c in calls)
    assert os.system is real
    assert safe_import._guarded_system(real)("echo hi") == 0
    assert calls == ["echo hi"]
