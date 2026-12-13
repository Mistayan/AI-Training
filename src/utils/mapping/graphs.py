"""Graph helpers: entities as networkx nodes, path lengths, and combat features extracted from a graph."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import networkx as nx

from src.bot_de_combat.training import features, heuristic_decision
from src.utils.mapping.arrays import get_city_pairs_distances
from src.utils.metrics import measure_perf

logger = logging.getLogger(__name__)

Entity = tuple[str, int, int]
"""``(name, x, y)``."""


def path_total_distance(graph: nx.Graph, path: Sequence[str], start_index: int = 0, end_index: int = -1) -> float:
    """
    Total distance of ``path`` (node labels) in a graph whose edges carry a ``distance`` attribute.

    :param start_index: index of the first node (default 0)
    :param end_index: index of the last node (default -1: the last node of the path)
    :raises KeyError: if two consecutive nodes are not connected
    """
    if end_index == -1:
        end_index = len(path) - 1
    return float(sum(graph.edges[path[i], path[i + 1]]["distance"] for i in range(start_index, end_index)))


@measure_perf
def entities_to_graph(
    entities: Iterable[Entity],
    pairs: Mapping[tuple[str, str], float] | None = None,
    with_edges: bool = True,
) -> nx.Graph:
    """
    One node per entity (attribute ``pos = (x, y)``) and, if ``with_edges``, one edge per pair with a ``distance``.

    :param pairs: precomputed ``{(name_a, name_b): distance}``; computed from ``entities`` when omitted.
    """
    entities = list(entities)
    graph = nx.Graph()
    for name, *coords in entities:
        graph.add_node(name, pos=tuple(coords))
    if with_edges:
        for (a, b), dist in (pairs or get_city_pairs_distances(entities)).items():
            graph.add_edge(a, b, distance=dist)
    return graph


def on_same_axis(me_pos: Sequence[float], other_pos: Sequence[float]) -> bool:
    """True if both positions share a column or a row."""
    return me_pos[0] == other_pos[0] or me_pos[1] == other_pos[1]


def _find_me(graph: nx.Graph) -> dict[str, Any]:
    for node in graph.nodes.values():
        if node.get("type") == "me":
            return node
    for name, node in graph.nodes.items():
        if str(name).upper().startswith("ME"):
            return node
    raise ValueError("The graph has no 'me' node (type='me' or a name starting with 'ME')")


def _as_arena_dict(node: Mapping[str, Any], full_state: bool = False) -> dict[str, Any]:
    x, y = node["pos"]
    return {
        "x": x,
        "y": y,
        "life": None if full_state else node.get("life"),
        "ammo": None if full_state else node.get("ammo"),
        "dir": node.get("dir"),
    }


@measure_perf
def extract_graph_features(graph: nx.Graph, compare_to_me: bool = True) -> tuple[list[list[float]], list[str]]:
    """
    Features and heuristic labels for every ``type == "bot"`` node, relative to the graph's "me" node.

    Features follow :data:`src.bot_de_combat.training.FEATURE_NAMES`; labels are
    :func:`~src.bot_de_combat.training.heuristic_decision` values (``"flee"``, ``"attack"``, ...).

    :param compare_to_me: use the me node's ``life`` / ``ammo``; if False, assume we are at full life and ammo.
    :raises ValueError: if the graph has no "me" node.
    """
    me = _as_arena_dict(_find_me(graph), full_state=not compare_to_me)
    feats: list[list[float]] = []
    labels: list[str] = []
    for node in graph.nodes.values():
        if node.get("type") != "bot":
            continue
        enemy = _as_arena_dict(node)
        feats.append(features(me, enemy))
        labels.append(heuristic_decision(me, enemy).value)
    logger.debug("Extracted %d samples from the graph", len(labels))
    return feats, labels
