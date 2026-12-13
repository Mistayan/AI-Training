"""Matplotlib view of a route between named grid points."""

from __future__ import annotations

from collections.abc import Sequence

from matplotlib import pyplot as plt
from matplotlib.figure import Figure

from src.utils.algo.ISolver import City


def display_path_on_map(
    cities: Sequence[City],
    fig_size: int,
    path: Sequence[str | int],
    name: str | None = None,
    show: bool = True,
) -> Figure:
    """Draw ``cities`` and the route ``path`` (city names or indices into ``cities``) on a grid.

    The y axis points down, as in the arena (origin top-left).

    :param fig_size: grid size, used for the axes limits.
    :param name: optional figure title (e.g. the solver name).
    :param show: call :func:`matplotlib.pyplot.show` before returning.
    :raises ValueError: if ``path`` names a city that is not in ``cities``.
    """
    names = [c[0] for c in cities]
    fig, ax = plt.subplots()
    ax.set_xlim(-1, fig_size)
    ax.set_ylim(fig_size, -1)
    if name:
        ax.set_title(str(name))
    for city_name, x, y in cities:
        ax.scatter(x, y, marker="o")
        ax.annotate(city_name, (x, y), textcoords="offset points", xytext=(0, 10), ha="center", fontsize=8)
    indices = [p if isinstance(p, int) else names.index(p) for p in path]
    ax.plot([cities[i][1] for i in indices], [cities[i][2] for i in indices])
    if show:
        plt.show()
    return fig
