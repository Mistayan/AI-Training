"""Backward-compatible fear-factor entry point.

The formula lives in :mod:`src.bot_de_combat.training` (:func:`~src.bot_de_combat.training.fear_factor`); this
module only adapts the old dictionary-based call.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any

from src.bot_de_combat.training import MAX_AMMO, MAX_LIFE, fear_score

logger = logging.getLogger(__name__)


def eval_fear_factor(our_bot: Mapping[str, Any], ref_bot: Mapping[str, Any]) -> float:
    """Fear factor of ``ref_bot`` as seen by ``our_bot``, in ``[0, 1]``.

    :param our_bot: the old "factors" mapping (``config.FACTORS``): ``MAP_MAX_DISTANCE`` gives the grid size; the
        penalty weights are no longer used. Optional ``life`` / ``ammo`` describe our own state (default: full).
    :param ref_bot: the enemy, with ``distance``, ``life``, ``ammo`` and an optional ``aligned`` flag (it is on our
        row/column within fire range) and ``facing`` flag.
    """
    max_distance = float(our_bot.get("MAP_MAX_DISTANCE", math.hypot(30, 30)))
    grid_size = max(1, round(max_distance / math.sqrt(2)))
    score = fear_score(
        distance=float(ref_bot["distance"]),
        enemy_life=float(ref_bot["life"]),
        enemy_ammo=float(ref_bot["ammo"]),
        my_life=float(our_bot.get("life", MAX_LIFE)),
        my_ammo=float(our_bot.get("ammo", MAX_AMMO)),
        aligned=bool(ref_bot.get("aligned", False)),
        enemy_facing=bool(ref_bot.get("facing", False)),
        grid_size=grid_size,
    )
    logger.debug("fear factor of %s = %.3f", dict(ref_bot), score)
    return score
