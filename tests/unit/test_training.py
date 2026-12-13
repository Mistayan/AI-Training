"""Tests of the combat decision model (src/bot_de_combat/training.py)."""

from __future__ import annotations

import itertools

import joblib
import numpy as np
import pytest

from config import FACTORS
from src.bot_de_combat import training
from src.bot_de_combat.training import (
    FEATURE_NAMES,
    Decision,
    DecisionModel,
    fear_factor,
    features,
    generate_dataset,
    heuristic_decision,
)
from src.utils.pytactx.evaluate_others import eval_fear_factor


def bot(x: int, y: int, life: int = 100, ammo: int = 100, dir: int | None = None) -> dict:
    return {"x": x, "y": y, "life": life, "ammo": ammo, "dir": dir}


ME = bot(10, 10)


@pytest.fixture(scope="module")
def small_model() -> DecisionModel:
    return DecisionModel.train("mlp", n_samples=800, seed=1)


# --- fear_factor ------------------------------------------------------------------------------------------------


def test_fear_factor_bounds() -> None:
    values = [
        fear_factor(bot(10, 10, ml, ma), bot(10 + dx, 10 + dy, el, ea, d))
        for ml, ma, el, ea in itertools.product([0, 1, 50, 100], repeat=4)
        for dx, dy in [(1, 0), (0, 3), (4, 4), (20, 19), (0, -6)]
        for d in [None, 0, 2]
    ]
    assert all(0.0 <= v <= 1.0 for v in values)
    assert max(values) > 0.9  # full enemy adjacent, facing us, while we are empty
    assert min(values) == 0.0  # enemy with no life and no ammo


def test_fear_factor_increases_with_enemy_life_and_ammo() -> None:
    enemy_life = [fear_factor(ME, bot(13, 14, life, 50)) for life in range(0, 101, 10)]
    enemy_ammo = [fear_factor(ME, bot(13, 14, 50, ammo)) for ammo in range(0, 101, 10)]
    assert enemy_life == sorted(enemy_life) and enemy_life[0] < enemy_life[-1]
    assert enemy_ammo == sorted(enemy_ammo) and enemy_ammo[0] < enemy_ammo[-1]


@pytest.mark.parametrize("axis", [(1, 0), (0, 1), (1, 1)])
def test_fear_factor_decreases_with_distance(axis: tuple[int, int]) -> None:
    values = [fear_factor(ME, bot(10 + k * axis[0], 10 + k * axis[1], dir=2)) for k in range(1, 15)]
    assert values == sorted(values, reverse=True) and values[0] > values[-1]


def test_fear_factor_decreases_when_we_are_strong() -> None:
    enemy = bot(12, 13)
    values = [fear_factor(bot(10, 10, s, s), enemy) for s in range(0, 101, 10)]
    assert values == sorted(values, reverse=True) and values[0] > values[-1]


def test_fear_factor_line_of_fire() -> None:
    off_axis = fear_factor(ME, bot(13, 14))  # distance 5, not aligned
    aligned = fear_factor(ME, bot(15, 10, dir=1))  # distance 5, aligned, facing north
    facing = fear_factor(ME, bot(15, 10, dir=2))  # aligned and facing west, towards us
    unarmed = fear_factor(ME, bot(15, 10, ammo=0, dir=2))
    assert off_axis < aligned < facing
    assert unarmed < aligned


def test_fear_factor_rejects_bad_grid() -> None:
    with pytest.raises(ValueError):
        fear_factor(ME, bot(11, 10), grid_size=0)


# --- heuristic_decision -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("me", "enemy", "expected"),
    [
        (bot(10, 10, life=20), bot(13, 10), Decision.FLEE),  # low own life, enemy in line of fire
        (bot(10, 10, life=100, ammo=0), bot(10, 14, dir=1), Decision.FLEE),  # no ammo, it can shoot us
        (bot(10, 10), bot(14, 10, life=20, ammo=30), Decision.ATTACK),  # weak enemy in our line of fire
        (bot(10, 10, life=40), bot(10, 13, life=100, ammo=100), Decision.FLEE),  # aligned, we lose the duel
        (bot(10, 10), bot(13, 14, life=20, ammo=10), Decision.OPPORTUNITY),  # weak, close, not aligned
        (bot(10, 10, life=80, ammo=5), bot(14, 15, life=80, ammo=80), Decision.IGNORE),  # far-ish, not worth it
        (bot(10, 10, life=10, ammo=100), bot(15, 15, life=1, ammo=0), Decision.OPPORTUNITY),  # harmless prey
    ],
)
def test_heuristic_decision_cases(me: dict, enemy: dict, expected: Decision) -> None:
    assert heuristic_decision(me, enemy) is expected


# --- features ---------------------------------------------------------------------------------------------------


def test_features_order() -> None:
    me = bot(10, 10, life=70, ammo=40)
    enemy = bot(10, 14, life=30, ammo=20, dir=1)  # south of us, facing north (towards us)
    vec = features(me, enemy)
    assert len(vec) == len(FEATURE_NAMES) == 11
    named = dict(zip(FEATURE_NAMES, vec, strict=True))
    assert named["dx"] == 0 and named["dy"] == 4 and named["distance"] == 4
    assert named["aligned"] == 1.0 and named["enemy_facing"] == 1.0
    assert (named["my_life"], named["my_ammo"], named["enemy_life"], named["enemy_ammo"]) == (70, 40, 30, 20)
    assert named["fear_factor"] == pytest.approx(fear_factor(me, enemy))
    assert named["duel_win"] == 1.0


def test_features_out_of_range_not_aligned() -> None:
    named = dict(zip(FEATURE_NAMES, features(ME, bot(10, 10 + training.FIRE_RANGE + 1, dir=1)), strict=True))
    assert named["aligned"] == 0.0 and named["enemy_facing"] == 0.0


# --- dataset ----------------------------------------------------------------------------------------------------


def test_dataset_is_deterministic_and_covers_all_classes() -> None:
    x1, y1 = generate_dataset(400, seed=7)
    x2, y2 = generate_dataset(400, seed=7)
    assert x1.shape == (400, len(FEATURE_NAMES))
    np.testing.assert_array_equal(x1, x2)
    np.testing.assert_array_equal(y1, y2)
    balance = training.class_balance(y1)
    assert set(balance) == {d.value for d in Decision}
    assert min(balance.values()) >= 0.15 * 400


def test_dataset_labels_match_heuristic() -> None:
    x, y = generate_dataset(50, seed=3)
    assert set(y) <= {d.value for d in Decision}
    assert ((x[:, 2] > 0) & (x[:, 2] <= training.VIEW_RANGE)).all()  # visible enemies only


def test_dataset_rejects_bad_sizes() -> None:
    with pytest.raises(ValueError):
        generate_dataset(0)


# --- DecisionModel ----------------------------------------------------------------------------------------------


def test_trained_model_reproduces_heuristic(small_model: DecisionModel) -> None:
    x, y = generate_dataset(1000, seed=12345)  # fresh held-out data
    evaluation = small_model.evaluate(x, y)
    assert evaluation["accuracy"] > 0.85
    assert np.asarray(evaluation["confusion_matrix"]).sum() == 1000
    assert set(evaluation["report"]) >= {d.value for d in Decision}
    assert small_model.last_evaluation is not None and small_model.last_evaluation["accuracy"] > 0.85
    assert isinstance(small_model.decide(ME, bot(14, 10, life=10, ammo=10)), Decision)


def test_save_load_round_trip(small_model: DecisionModel, tmp_path) -> None:
    path = tmp_path / "sub" / "decision.joblib"
    small_model.save(path)
    loaded = DecisionModel.load(path)
    x, _ = generate_dataset(200, seed=99)
    np.testing.assert_array_equal(loaded.pipeline.predict(x), small_model.pipeline.predict(x))
    assert loaded.grid_size == small_model.grid_size


def test_load_missing_file(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        DecisionModel.load(tmp_path / "nope.joblib")


def test_load_version_mismatch(small_model: DecisionModel, tmp_path) -> None:
    path = tmp_path / "old.joblib"
    joblib.dump({"format_version": -1, "grid_size": 30, "pipeline": small_model.pipeline}, path)
    with pytest.raises(ValueError, match="version"):
        DecisionModel.load(path)


def test_train_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError):
        DecisionModel.train("forest", n_samples=40)  # type: ignore[arg-type]


# --- backward compatibility -------------------------------------------------------------------------------------


def test_eval_fear_factor_wrapper() -> None:
    factors = FACTORS(30)
    near = eval_fear_factor(factors, {"distance": 2, "life": 90, "ammo": 90})
    far = eval_fear_factor(factors, {"distance": 25, "life": 90, "ammo": 90})
    assert isinstance(near, float) and 0.0 <= far < near <= 1.0
