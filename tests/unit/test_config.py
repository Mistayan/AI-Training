from __future__ import annotations

import pytest

from config import ConfigError, Settings

BASE = {"arena": "arena", "username": "u", "password": "p", "broker_address": "127.0.0.1"}


@pytest.mark.parametrize("robot_id", ["", "a b", "a/b", "a+b", "#", "x" * 33])
def test_robot_id_must_be_a_valid_topic_level(robot_id: str) -> None:
    with pytest.raises(ConfigError):
        Settings(robot_id=robot_id, **BASE)


def test_from_env_reads_file_then_environment_then_overrides(tmp_path, monkeypatch) -> None:
    env = tmp_path / ".env"
    env.write_text("ROBOTID=from-file\nARENA=a1\nUSERNAME=u\nPASSWORD=p\nBROKERADDRESS=h\nBROKERPORT=1884\n")
    monkeypatch.setenv("ARENA", "from-env")
    monkeypatch.delenv("ROBOTID", raising=False)
    settings = Settings.from_env(env, robot_id="override")
    assert (settings.robot_id, settings.arena, settings.broker_port) == ("override", "from-env", 1884)


def test_missing_keys_are_listed(tmp_path, monkeypatch) -> None:
    for key in ("ROBOTID", "ARENA", "USERNAME", "PASSWORD", "BROKERADDRESS"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ConfigError, match="ROBOTID"):
        Settings.from_env(tmp_path / "missing.env")
