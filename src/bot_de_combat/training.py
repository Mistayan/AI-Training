"""Combat decision model: what to do about one visible enemy.

The module has three layers (see docs/CONTRACTS.md, section 6):

1. :func:`fear_factor` - a bounded, documented danger score in ``[0, 1]``.
2. :func:`heuristic_decision` - hand-written rules on top of the fear factor and our own state. It labels the
   training data *and* is the fallback the bot uses when no trained model is available.
3. :class:`DecisionModel` - a scikit-learn pipeline (``StandardScaler`` + ``SVC`` or ``MLPClassifier``) trained to
   reproduce the heuristic from :func:`features`, saved and loaded with joblib.

``me`` / ``enemy`` are mappings with the arena keys ``x, y, life, ammo, dir`` (enemy entries come from the
player ``range``). Missing ``life`` / ``ammo`` default to full, a missing ``dir`` means "unknown".

CLI::

    python -m src.bot_de_combat.training --model mlp --samples 5000 --out models/decision.joblib [--seed 42]
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import joblib
import numpy as np
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from sklearn.model_selection import GridSearchCV, StratifiedKFold, train_test_split
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

logger = logging.getLogger(__name__)

# --- Game constants (defaults of arena.engine.ArenaConfig) ------------------------------------------------------
MAX_LIFE: int = 100
MAX_AMMO: int = 100
FIRE_RANGE: int = 6
"""Tiles a shot travels."""
VIEW_RANGE: float = 8.0
"""Euclidean radius in which other players are listed in ``range``."""
FIRE_DAMAGE: int = 10
"""Life lost per hit (one shot per tick)."""

MODEL_FORMAT_VERSION: int = 1
"""Bumped whenever the saved payload or :data:`FEATURE_NAMES` change."""

# Direction deltas, same numbering as the arena: 0 EAST, 1 NORTH, 2 WEST, 3 SOUTH (y grows to the south).
_DIR_DELTAS: dict[int, tuple[int, int]] = {0: (1, 0), 1: (0, -1), 2: (-1, 0), 3: (0, 1)}

FEATURE_NAMES: tuple[str, ...] = (
    "dx",  # enemy.x - me.x (tiles)
    "dy",  # enemy.y - me.y (tiles)
    "distance",  # Euclidean distance (tiles)
    "aligned",  # 1.0 if same row or column and within FIRE_RANGE, else 0.0
    "enemy_facing",  # 1.0 if aligned and the enemy's dir points at us, else 0.0
    "my_life",  # 0..100
    "my_ammo",  # 0..100
    "enemy_life",  # 0..100
    "enemy_ammo",  # 0..100
    "fear_factor",  # fear_factor(me, enemy) with the default grid size
    "duel_win",  # 1.0 if we win a face-to-face shoot-out (see _wins_duel), else 0.0
)


class Decision(StrEnum):
    """What to do about one enemy."""

    FLEE = "flee"
    """Get out of its line of fire / range."""
    ATTACK = "attack"
    """Shoot it now: it is in our line of fire and we win the exchange."""
    OPPORTUNITY = "opportunity"
    """Weak target nearby: move to align with it, then attack."""
    IGNORE = "ignore"
    """Neither a threat nor worth the detour."""


# --- Small helpers ----------------------------------------------------------------------------------------------


def _clip01(value: float) -> float:
    return min(1.0, max(0.0, value))


def _stat(entity: Mapping[str, Any], key: str, maximum: int) -> float:
    """``entity[key]`` clipped to ``[0, maximum]``; a missing or ``None`` value means full."""
    value = entity.get(key)
    if value is None:
        return float(maximum)
    return float(min(maximum, max(0, value)))


def _geometry(me: Mapping[str, Any], enemy: Mapping[str, Any]) -> tuple[float, float, float, bool, bool]:
    """``(dx, dy, distance, aligned, enemy_facing)`` from ``me`` to ``enemy``."""
    dx = float(enemy["x"]) - float(me["x"])
    dy = float(enemy["y"]) - float(me["y"])
    distance = math.hypot(dx, dy)
    aligned = (dx == 0 or dy == 0) and 0 < distance <= FIRE_RANGE
    facing = False
    enemy_dir = enemy.get("dir")
    if aligned and enemy_dir is not None:
        delta = _DIR_DELTAS.get(int(enemy_dir) % 4)
        # The enemy faces us if its direction points from it towards us, i.e. along (-dx, -dy).
        facing = delta == (int(-math.copysign(1, dx)) if dx else 0, int(-math.copysign(1, dy)) if dy else 0)
    return dx, dy, distance, aligned, facing


def _shots_to_kill(life: float) -> int:
    return max(1, math.ceil(life / FIRE_DAMAGE))


def _wins_duel(my_life: float, my_ammo: float, enemy_life: float, enemy_ammo: float) -> bool:
    """True if, both firing every tick, we kill the enemy before it kills us.

    We need ``ceil(enemy_life / FIRE_DAMAGE)`` shots and enough ammo for them; the enemy is harmless
    if it runs out of ammo before killing us. Equal shot counts count as a win on purpose: it assumes
    we open fire first (we start the fight). The arena resolves shots simultaneously, so if both start
    on the same tick, both die.
    """
    mine = _shots_to_kill(enemy_life)
    theirs = _shots_to_kill(my_life)
    if my_ammo < mine:
        return False
    return enemy_ammo < theirs or mine <= theirs


# --- Fear factor ------------------------------------------------------------------------------------------------

# Weights of the fear-factor terms (documented in fear_factor).
_W_ENEMY_LIFE = 0.5
_W_ENEMY_AMMO = 0.5
_W_BASE = 0.3
_W_PROXIMITY = 0.4
_W_LINE_OF_FIRE = 0.3
_W_OWN_STRENGTH = 0.5


def fear_score(
    distance: float,
    enemy_life: float,
    enemy_ammo: float,
    my_life: float = MAX_LIFE,
    my_ammo: float = MAX_AMMO,
    aligned: bool = False,
    enemy_facing: bool = False,
    grid_size: int = 30,
) -> float:
    """Fear factor from already extracted values (see :func:`fear_factor` for the formula)."""
    if grid_size <= 0:
        raise ValueError(f"grid_size must be positive, got {grid_size}")
    distance = min(max(0.0, float(distance)), math.hypot(grid_size, grid_size))
    enemy_power = _W_ENEMY_LIFE * _clip01(enemy_life / MAX_LIFE) + _W_ENEMY_AMMO * _clip01(enemy_ammo / MAX_AMMO)
    proximity = math.exp(-distance / FIRE_RANGE)
    line_of_fire = (0.6 + 0.4 * enemy_facing) if aligned and enemy_ammo > 0 else 0.0
    exposure = _W_BASE + _W_PROXIMITY * proximity + _W_LINE_OF_FIRE * line_of_fire
    own_strength = 0.5 * _clip01(my_life / MAX_LIFE) + 0.5 * _clip01(my_ammo / MAX_AMMO)
    resilience = 1.0 - _W_OWN_STRENGTH * own_strength
    return _clip01(enemy_power * exposure * resilience)


def fear_factor(me: Mapping[str, Any], enemy: Mapping[str, Any], grid_size: int = 30) -> float:
    """How dangerous ``enemy`` is to ``me``, in ``[0, 1]`` (0 = harmless, 1 = deadly).

    ``fear = enemy_power x exposure x resilience``, each factor in ``[0, 1]``:

    - ``enemy_power = 0.5 x life/100 + 0.5 x ammo/100``: a healthy, well armed enemy is dangerous; an enemy
      with neither life nor ammo is not. Increases with both.
    - ``exposure = 0.3 + 0.4 x proximity + 0.3 x line_of_fire``:

      * ``proximity = exp(-distance / FIRE_RANGE)``: 1 at contact, ~0.37 at fire range, decreasing with distance
        (distance is clipped to the grid diagonal, the only use of ``grid_size``);
      * ``line_of_fire`` is 0 unless the enemy is on our row/column within ``FIRE_RANGE`` and has ammo (it can hit
        us after at most one turning tick): then 0.6, or 1.0 if it already faces us;
      * the 0.3 base keeps a distant strong enemy from being "harmless": it can still come closer.

    - ``resilience = 1 - 0.5 x (0.5 x my_life/100 + 0.5 x my_ammo/100)``: the same enemy is half as frightening
      when we are at full life and ammo than when we are empty.

    The result is non-decreasing in enemy life and ammo, non-increasing in distance and in our own life and ammo,
    and approaches 1 only for a full enemy next to us, facing us, while we have neither life nor ammo.
    """
    _, _, distance, aligned, facing = _geometry(me, enemy)
    return fear_score(
        distance,
        _stat(enemy, "life", MAX_LIFE),
        _stat(enemy, "ammo", MAX_AMMO),
        _stat(me, "life", MAX_LIFE),
        _stat(me, "ammo", MAX_AMMO),
        aligned=aligned,
        enemy_facing=facing,
        grid_size=grid_size,
    )


# --- Heuristic oracle -------------------------------------------------------------------------------------------

FLEE_FEAR: float = 0.45
"""Fear above which we always flee."""
LOW_LIFE: float = 30
"""Own life at or below which any non-trivial threat makes us flee."""
LOW_LIFE_FEAR: float = 0.15
WEAK_FEAR: float = 0.3
"""Fear below which an enemy within :data:`OPPORTUNITY_RANGE` is worth hunting."""
OPPORTUNITY_RANGE: float = 2 * FIRE_RANGE


def heuristic_decision(me: Mapping[str, Any], enemy: Mapping[str, Any], grid_size: int = 30) -> Decision:
    """Rule-based decision, applied in this order (first match wins):

    1. ``FLEE`` if our life <= :data:`LOW_LIFE` and fear >= :data:`LOW_LIFE_FEAR` (low life: avoid any real threat).
    2. ``FLEE`` if we have no ammo and the enemy can shoot us (it is aligned within fire range with ammo).
    3. ``ATTACK`` if the enemy is in our line of fire (aligned within ``FIRE_RANGE``) and we win the shoot-out
       (we kill it with the ammo we have before it kills us, ties to us).
    4. ``FLEE`` if fear >= :data:`FLEE_FEAR`, or if the enemy is aligned with us and we would lose the shoot-out.
    5. ``OPPORTUNITY`` if fear < :data:`WEAK_FEAR`, the enemy is within :data:`OPPORTUNITY_RANGE` and we would win
       the shoot-out once aligned (worth moving to align with it).
    6. ``IGNORE`` otherwise.
    """
    _, _, distance, aligned, _ = _geometry(me, enemy)
    my_life, my_ammo = _stat(me, "life", MAX_LIFE), _stat(me, "ammo", MAX_AMMO)
    enemy_life, enemy_ammo = _stat(enemy, "life", MAX_LIFE), _stat(enemy, "ammo", MAX_AMMO)
    fear = fear_factor(me, enemy, grid_size)
    win = _wins_duel(my_life, my_ammo, enemy_life, enemy_ammo)

    if my_life <= LOW_LIFE and fear >= LOW_LIFE_FEAR:
        return Decision.FLEE
    if my_ammo <= 0 and aligned and enemy_ammo > 0:
        return Decision.FLEE
    if aligned and win:
        return Decision.ATTACK
    if fear >= FLEE_FEAR or (aligned and enemy_ammo > 0):
        return Decision.FLEE
    if fear < WEAK_FEAR and distance <= OPPORTUNITY_RANGE and win:
        return Decision.OPPORTUNITY
    return Decision.IGNORE


# --- Features and dataset ---------------------------------------------------------------------------------------


def features(me: Mapping[str, Any], enemy: Mapping[str, Any]) -> list[float]:
    """Feature vector of one (me, enemy) pair, in the order of :data:`FEATURE_NAMES`."""
    dx, dy, distance, aligned, facing = _geometry(me, enemy)
    my_life, my_ammo = _stat(me, "life", MAX_LIFE), _stat(me, "ammo", MAX_AMMO)
    enemy_life, enemy_ammo = _stat(enemy, "life", MAX_LIFE), _stat(enemy, "ammo", MAX_AMMO)
    return [
        dx,
        dy,
        distance,
        float(aligned),
        float(facing),
        my_life,
        my_ammo,
        enemy_life,
        enemy_ammo,
        fear_factor(me, enemy),
        float(_wins_duel(my_life, my_ammo, enemy_life, enemy_ammo)),
    ]


def _random_stat(rng: np.random.Generator, maximum: int, low: int) -> int:
    """Mostly uniform, with extra mass at the extremes (fresh spawn / empty), as seen in real fights."""
    roll = rng.random()
    if roll < 0.1:
        return maximum
    if roll < 0.15:
        return low
    return int(rng.integers(low, maximum + 1))


def _random_pair(rng: np.random.Generator, grid_size: int) -> tuple[dict[str, int], dict[str, int]]:
    """A realistic (me, enemy) pair: the enemy is visible (within VIEW_RANGE), often on our row/column."""
    me = {
        "x": int(rng.integers(0, grid_size)),
        "y": int(rng.integers(0, grid_size)),
        "life": _random_stat(rng, MAX_LIFE, 1),
        "ammo": _random_stat(rng, MAX_AMMO, 0),
        "dir": int(rng.integers(0, 4)),
    }
    reach = int(VIEW_RANGE)
    while True:
        if rng.random() < 0.4:  # aligned on a row or a column
            offset = int(rng.integers(1, reach + 1)) * int(rng.choice([-1, 1]))
            dx, dy = (offset, 0) if rng.random() < 0.5 else (0, offset)
        else:
            dx, dy = (int(v) for v in rng.integers(-reach, reach + 1, size=2))
        x, y = me["x"] + dx, me["y"] + dy
        if (dx or dy) and math.hypot(dx, dy) <= VIEW_RANGE and 0 <= x < grid_size and 0 <= y < grid_size:
            break
    enemy = {
        "x": x,
        "y": y,
        "life": _random_stat(rng, MAX_LIFE, 1),
        "ammo": _random_stat(rng, MAX_AMMO, 0),
        "dir": int(rng.integers(0, 4)),
    }
    return me, enemy


def generate_dataset(n_samples: int, grid_size: int = 30, seed: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Random (me, enemy) situations labelled by :func:`heuristic_decision`.

    A pool of ``2 x n_samples`` situations is drawn, then rebalanced: each class gets up to ``n_samples / 4``
    samples, and the remaining slots are filled with the leftover samples (so a rare class is kept whole rather than
    oversampled). Deterministic for a given ``seed``.

    :return: ``(X, y)`` with ``X`` of shape ``(n_samples, len(FEATURE_NAMES))`` and ``y`` the decision values (str).
    :raises ValueError: if ``n_samples`` is not positive or ``grid_size < 2``.
    """
    if n_samples <= 0:
        raise ValueError(f"n_samples must be positive, got {n_samples}")
    if grid_size < 2:
        raise ValueError(f"grid_size must be at least 2, got {grid_size}")
    rng = np.random.default_rng(seed)
    pool_x: list[list[float]] = []
    pool_y: list[str] = []
    for _ in range(2 * n_samples):
        me, enemy = _random_pair(rng, grid_size)
        pool_x.append(features(me, enemy))
        pool_y.append(heuristic_decision(me, enemy, grid_size).value)
    labels = np.array(pool_y)
    logger.debug("Raw class balance: %s", dict(Counter(pool_y)))

    quota = n_samples // len(Decision)
    chosen: list[int] = []
    leftovers: list[int] = []
    for decision in Decision:
        indices = rng.permutation(np.flatnonzero(labels == decision.value))
        chosen.extend(indices[:quota].tolist())
        leftovers.extend(indices[quota:].tolist())
    missing = n_samples - len(chosen)
    if missing > 0:
        chosen.extend(rng.choice(np.array(leftovers), size=missing, replace=False).tolist())
    order = rng.permutation(np.array(chosen))
    x = np.asarray(pool_x, dtype=float)[order]
    y = labels[order]
    logger.info("Dataset of %d samples, class balance: %s", len(y), class_balance(y))
    return x, y


def class_balance(y: Sequence[str] | np.ndarray) -> dict[str, int]:
    """Number of samples per decision value (every :class:`Decision` is listed, possibly with 0)."""
    counts = Counter(str(v) for v in y)
    return {d.value: counts.get(d.value, 0) for d in Decision}


# --- Model ------------------------------------------------------------------------------------------------------


def _search(kind: Literal["svm", "mlp"], seed: int) -> tuple[Pipeline, dict[str, list[Any]]]:
    if kind == "svm":
        pipeline = Pipeline([("scaler", StandardScaler()), ("clf", SVC(kernel="rbf", random_state=seed))])
        grid: dict[str, list[Any]] = {"clf__C": [1.0, 10.0, 100.0], "clf__gamma": ["scale", 0.05]}
    elif kind == "mlp":
        mlp = MLPClassifier(max_iter=1000, random_state=seed)
        pipeline = Pipeline([("scaler", StandardScaler()), ("clf", mlp)])
        grid = {"clf__hidden_layer_sizes": [(32, 16), (64, 32)], "clf__alpha": [1e-4, 1e-3]}
    else:
        raise ValueError(f"Unknown model kind {kind!r}, expected 'svm' or 'mlp'")
    return pipeline, grid


class DecisionModel:
    """A trained classifier mapping :func:`features` to a :class:`Decision`."""

    def __init__(self, pipeline: Pipeline, grid_size: int = 30) -> None:
        self.pipeline = pipeline
        self.grid_size = grid_size
        self.last_evaluation: dict[str, Any] | None = None
        """Held-out evaluation computed by :meth:`train` (``None`` for a loaded or hand-built model)."""

    @classmethod
    def train(
        cls, kind: Literal["svm", "mlp"] = "mlp", n_samples: int = 5000, grid_size: int = 30, seed: int = 42
    ) -> DecisionModel:
        """Generate a dataset, grid-search the pipeline with stratified 3-fold CV, and evaluate on a held-out 20 %.

        The held-out evaluation is stored in :attr:`last_evaluation`.
        """
        x, y = generate_dataset(n_samples, grid_size, seed)
        x_train, x_test, y_train, y_test = train_test_split(x, y, test_size=0.2, stratify=y, random_state=seed)
        pipeline, grid = _search(kind, seed)
        search = GridSearchCV(
            pipeline, grid, cv=StratifiedKFold(n_splits=3, shuffle=True, random_state=seed), n_jobs=-1, refit=True
        )
        started = time.perf_counter()
        search.fit(x_train, y_train)
        logger.info(
            "Trained %s in %.1f s: best params %s (CV accuracy %.3f)",
            kind,
            time.perf_counter() - started,
            search.best_params_,
            search.best_score_,
        )
        model = cls(search.best_estimator_, grid_size)
        model.last_evaluation = model.evaluate(x_test, y_test)
        model.last_evaluation["best_params"] = search.best_params_
        model.last_evaluation["cv_accuracy"] = float(search.best_score_)
        return model

    def decide(self, me: Mapping[str, Any], enemy: Mapping[str, Any]) -> Decision:
        """Predicted decision for one enemy."""
        prediction = self.pipeline.predict(np.asarray([features(me, enemy)], dtype=float))[0]
        return Decision(str(prediction))

    def evaluate(self, X: Any, y: Any) -> dict[str, Any]:
        """``{"accuracy": float, "labels": [...], "confusion_matrix": [[...]], "report": {...}}``.

        Rows / columns of the confusion matrix follow ``labels`` (every :class:`Decision` value).
        """
        y_true = np.asarray(y).astype(str)
        y_pred = self.pipeline.predict(np.asarray(X, dtype=float)).astype(str)
        labels = [d.value for d in Decision]
        return {
            "accuracy": float(accuracy_score(y_true, y_pred)),
            "labels": labels,
            "confusion_matrix": confusion_matrix(y_true, y_pred, labels=labels).tolist(),
            "report": classification_report(y_true, y_pred, labels=labels, output_dict=True, zero_division=0),
        }

    def save(self, path: str | os.PathLike[str]) -> None:
        """Save with joblib (parent directories are created)."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format_version": MODEL_FORMAT_VERSION,
            "feature_names": list(FEATURE_NAMES),
            "grid_size": self.grid_size,
            "pipeline": self.pipeline,
        }
        joblib.dump(payload, target)
        logger.info("Decision model saved to %s", target)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> DecisionModel:
        """Load a model saved by :meth:`save`.

        :raises FileNotFoundError: if ``path`` does not exist.
        :raises ValueError: if the file is not a decision model or was saved with another format version.
        """
        source = Path(path)
        if not source.is_file():
            raise FileNotFoundError(f"No decision model at {source}")
        payload = joblib.load(source)
        if not isinstance(payload, dict) or "pipeline" not in payload:
            raise ValueError(f"{source} is not a decision model file")
        version = payload.get("format_version")
        if version != MODEL_FORMAT_VERSION:
            raise ValueError(f"{source}: model format version {version}, expected {MODEL_FORMAT_VERSION}; retrain it")
        return cls(payload["pipeline"], int(payload["grid_size"]))


# --- CLI --------------------------------------------------------------------------------------------------------


def format_evaluation(evaluation: Mapping[str, Any]) -> str:
    """Human-readable summary of :meth:`DecisionModel.evaluate` output."""
    labels: list[str] = evaluation["labels"]
    width = max(len(label) for label in labels) + 2
    lines = [f"accuracy: {evaluation['accuracy']:.3f}"]
    if "cv_accuracy" in evaluation:
        lines.append(f"cv accuracy: {evaluation['cv_accuracy']:.3f}  best params: {evaluation['best_params']}")
    lines.append("confusion matrix (rows = true, columns = predicted):")
    lines.append(" " * width + "".join(label.rjust(width) for label in labels))
    for label, row in zip(labels, evaluation["confusion_matrix"], strict=True):
        lines.append(label.ljust(width) + "".join(str(v).rjust(width) for v in row))
    lines.append(f"{'class':<{width}}{'precision':>10}{'recall':>10}{'f1':>10}{'support':>10}")
    for label in labels:
        stats = evaluation["report"][label]
        lines.append(
            f"{label:<{width}}{stats['precision']:>10.3f}{stats['recall']:>10.3f}"
            f"{stats['f1-score']:>10.3f}{int(stats['support']):>10d}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train the combat decision model from the heuristic oracle.")
    parser.add_argument("--model", choices=["svm", "mlp"], default="mlp")
    parser.add_argument("--samples", type=int, default=5000)
    parser.add_argument("--grid-size", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", default="models/decision.joblib")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    model = DecisionModel.train(args.model, args.samples, args.grid_size, args.seed)
    assert model.last_evaluation is not None
    print(format_evaluation(model.last_evaluation))
    model.save(args.out)
    print(f"saved to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
