"""Obstacle detection from the robot camera: gradient features + linear SVM.

Usage (needs a reachable jusdeliens camera server, which may no longer exist)::

    python detectobstacle.py --camera CamXXXX --filter MyName record --category 1 --images 50
    python detectobstacle.py --camera CamXXXX --filter MyName run

Features of one image (on one channel ``L``, saturation by default):

1. gradient magnitude at every interior pixel, by central differences:
   ``√((L(x+1,y) − L(x−1,y))² + (L(x,y+1) − L(x,y−1))²)``;
2. the image is summarised by the mean and the variance of those magnitudes.
"""

from __future__ import annotations

import argparse
import csv
import logging
from collections.abc import Callable
from pathlib import Path

import numpy as np

_log = logging.getLogger(__name__)
PixelReader = Callable[[int, int], float]
HEADER = ("grad_mean", "grad_var", "category")


def characterize(read: PixelReader, width: int, height: int) -> tuple[float, float]:
    """Return ``(mean, variance)`` of the gradient magnitude over the interior pixels of the image.

    The border pixels are skipped because central differences need both neighbours.
    :raises ValueError: if the image is smaller than 3×3.
    """
    if width < 3 or height < 3:
        raise ValueError(f"image too small for central differences: {width}x{height}")
    channel = np.array([[read(x, y) for x in range(width)] for y in range(height)], dtype=float)
    gx = channel[1:-1, 2:] - channel[1:-1, :-2]
    gy = channel[2:, 1:-1] - channel[:-2, 1:-1]
    magnitude = np.hypot(gx, gy)
    return float(magnitude.mean()), float(magnitude.var())


def record(camera, category: int, out: Path, images: int) -> None:
    """Append the features of ``images`` camera frames labelled ``category`` to ``out``."""
    new_file = not out.exists()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", newline="", encoding="utf-8") as fp:
        writer = csv.writer(fp)
        if new_file:
            writer.writerow(HEADER)
        saved = 0
        while saved < images:
            camera.actualiser()
            if not camera.estConnecte:
                continue
            mean, var = characterize(camera.lirePixelSaturation, camera.largeur, camera.hauteur)
            writer.writerow((mean, var, category))
            saved += 1
            _log.info("frame %d/%d: mean=%.2f var=%.2f", saved, images, mean, var)


def train(data: Path):
    """Train a linear SVM on the recorded features and log its evaluation on a held-out 20 %."""
    import pandas as pd
    from sklearn.metrics import classification_report, confusion_matrix
    from sklearn.model_selection import train_test_split
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.svm import SVC

    if not data.is_file():
        raise FileNotFoundError(f"no training data at {data}: run the 'record' command first")
    frame = pd.read_csv(data)
    x, y = frame[list(HEADER[:2])].to_numpy(), frame[HEADER[2]].to_numpy()
    if len(set(y)) < 2:
        raise ValueError("training data needs images of both categories (0 = no obstacle, 1 = obstacle)")
    x_train, x_test, y_train, y_test = train_test_split(x, y, test_size=0.2, stratify=y, random_state=0)
    classifier = make_pipeline(StandardScaler(), SVC(kernel="linear"))
    classifier.fit(x_train, y_train)
    y_pred = classifier.predict(x_test)
    _log.info("confusion matrix:\n%s", confusion_matrix(y_test, y_pred))
    _log.info("report:\n%s", classification_report(y_test, y_pred))
    return classifier


def run(camera, classifier) -> None:
    """Classify camera frames forever (Ctrl+C to stop)."""
    while True:
        camera.actualiser()
        if not camera.estConnecte:
            continue
        features = np.array(characterize(camera.lirePixelSaturation, camera.largeur, camera.hauteur))
        label = classifier.predict(features.reshape(1, -1))[0]
        _log.info("obstacle" if label == 1 else "no obstacle")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--camera", required=True, help="camera id written on the camera card, e.g. CamXXXX")
    parser.add_argument("--filter", required=True, help="your filter id (usually FirstnameLASTNAME)")
    parser.add_argument("--server", default="mqtt.jusdeliens.com")
    parser.add_argument("--data", type=Path, default=Path(__file__).resolve().parents[2] / "csv" / "imgs.csv")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record", help="record labelled training images")
    rec.add_argument("--category", type=int, choices=(0, 1), required=True, help="0: no obstacle, 1: obstacle")
    rec.add_argument("--images", type=int, default=50)
    sub.add_parser("run", help="train on the recorded data, then classify the live feed")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    import pyscopx  # local vendored client; imported late so this module stays importable without it

    camera = pyscopx.Camera(cameraId=args.camera, filtreId=args.filter, server=args.server)
    if args.command == "record":
        record(camera, args.category, args.data, args.images)
    else:
        run(camera, train(args.data))


if __name__ == "__main__":
    main()
