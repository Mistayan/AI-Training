from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest

_PATH = Path(__file__).resolve().parents[2] / "src" / "images recognition" / "detectobstacle.py"
_spec = importlib.util.spec_from_file_location("detectobstacle", _PATH)
detectobstacle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(detectobstacle)


def test_flat_image_has_no_gradient() -> None:
    assert detectobstacle.characterize(lambda x, y: 7.0, 5, 4) == (0.0, 0.0)


def test_matches_a_direct_computation() -> None:
    rng = np.random.default_rng(0)
    image = rng.integers(0, 255, size=(6, 8)).astype(float)  # rows = y, columns = x

    def read(x: int, y: int) -> float:
        return image[y, x]

    mags = [np.hypot(image[y, x + 1] - image[y, x - 1], image[y + 1, x] - image[y - 1, x])
            for y in range(1, 5) for x in range(1, 7)]
    mean, var = detectobstacle.characterize(read, 8, 6)
    # The old script overwrote the variance accumulator (`=` instead of `+=`): check the real variance.
    assert mean == pytest.approx(np.mean(mags))
    assert var == pytest.approx(np.var(mags))


def test_too_small_image() -> None:
    with pytest.raises(ValueError):
        detectobstacle.characterize(lambda x, y: 0.0, 2, 5)
