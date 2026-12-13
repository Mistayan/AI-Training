"""Random test data: cities on a grid, and graphs of bots around "me" for the combat decision model.

The combat dataset used for training is :func:`src.bot_de_combat.training.generate_dataset`; the graph-based
helpers here produce the same features and labels, for visualisation.
"""

from __future__ import annotations

import logging
import math
import random
from collections.abc import Mapping, Sequence

import networkx as nx

from src.bot_de_combat.training import FEATURE_NAMES, MAX_AMMO, MAX_LIFE, fear_factor, heuristic_decision
from src.utils.mapping.arrays import get_city_pairs_distances
from src.utils.mapping.graphs import Entity, entities_to_graph, extract_graph_features
from src.utils.metrics import measure_perf
from src.utils.my_maths import euclidean_distance

logger = logging.getLogger(__name__)


def random_cities(nb_cities: int, map_size: int, initials: str = "city ") -> list[Entity]:
    """
    ``nb_cities`` entities on distinct random tiles of a ``map_size`` x ``map_size`` grid.

    :param initials: name prefix; names are ``initials + "1"``, ``initials + "2"``, ...
    :return: ``[(name, x, y), ...]`` with ``0 <= x, y < map_size``
    :raises ValueError: if the grid has fewer tiles than ``nb_cities``.
    """
    if nb_cities > map_size * map_size:
        raise ValueError(f"Cannot place {nb_cities} cities on a {map_size}x{map_size} grid")
    taken: set[tuple[int, int]] = set()
    cities: list[Entity] = []
    for i in range(nb_cities):
        x, y = random.randrange(map_size), random.randrange(map_size)
        while (x, y) in taken:
            x, y = random.randrange(map_size), random.randrange(map_size)
        taken.add((x, y))
        cities.append((f"{initials}{i + 1}", x, y))
    return cities


def _grid_size(factors: Mapping[str, float] | None) -> int:
    """Grid size from a ``config.FACTORS`` mapping (its ``MAP_MAX_DISTANCE`` is the grid diagonal)."""
    if not factors or "MAP_MAX_DISTANCE" not in factors:
        return 30
    return max(1, round(factors["MAP_MAX_DISTANCE"] / math.sqrt(2)))


@measure_perf
def generate_entities_map(
    me: Entity, bots_map: Sequence[Entity], factors: Mapping[str, float] | None = None, with_edges: bool = False
) -> nx.Graph:
    """
    Graph of ``bots_map`` plus the ``me`` node, every bot linked to me.

    Missing ``life`` / ``ammo`` are drawn at random (1..100). Bot nodes get ``distance``, ``type``
    (``"bot"`` if the name starts with "bot", ``"#"`` otherwise), ``fear_factor`` and ``decision``; the me node gets
    ``type = "me"`` and full life / ammo. Edges me-bot carry ``distance`` and ``fear_factor``.

    :param factors: ``config.FACTORS(grid_size)``, only used for the grid size.
    """
    grid_size = _grid_size(factors)
    pairs = get_city_pairs_distances(list(bots_map)) if with_edges else None
    graph = entities_to_graph(bots_map, pairs, with_edges=with_edges)
    me_name, me_pos = me[0], tuple(me[1:])
    graph.add_node(me_name, pos=me_pos, type="me", life=MAX_LIFE, ammo=MAX_AMMO)
    me_state = {"x": me_pos[0], "y": me_pos[1], "life": MAX_LIFE, "ammo": MAX_AMMO}
    for name, node in list(graph.nodes.items()):
        if name == me_name:
            continue
        node.setdefault("life", random.randint(1, MAX_LIFE))
        node.setdefault("ammo", random.randint(1, MAX_AMMO))
        node["distance"] = int(euclidean_distance(me_pos, node["pos"]))
        node["type"] = "bot" if str(name).lower().startswith("bot") else "#"
        enemy = {"x": node["pos"][0], "y": node["pos"][1], "life": node["life"], "ammo": node["ammo"]}
        ff = round(fear_factor(me_state, enemy, grid_size), 2)
        node["fear_factor"] = ff
        node["decision"] = heuristic_decision(me_state, enemy, grid_size).value
        graph.add_edge(me_name, name, distance=node["distance"], fear_factor=ff)
    logger.debug("Generated entities map: %s", graph)
    return graph


@measure_perf
def generate_data_fear_factor(
    nb_bots: int, grid_size: int, factors: Mapping[str, float] | None = None, display: bool = False
) -> tuple[list[list[float]], list[str], list[str]]:
    """
    Random bots around a random "me", as ``(features, labels, feature_names)``.

    Features follow :data:`src.bot_de_combat.training.FEATURE_NAMES`, labels are heuristic decisions.

    :param factors: ``config.FACTORS(grid_size)`` (optional, derived from ``grid_size`` when omitted)
    :param display: plot the graph (imports matplotlib)
    """
    bots_map = random_cities(nb_bots + 1, grid_size, "bot")
    me_entity = ("ME1", *bots_map.pop()[1:])  # a free tile, distinct from every bot
    graph = generate_entities_map(
        me_entity, bots_map, factors or {"MAP_MAX_DISTANCE": math.hypot(grid_size, grid_size)}
    )
    if display:
        from src.utils.plt.graphs import display_all_figs_from_graph

        display_all_figs_from_graph(graph, grid_size, colors_only=True)
    feats, labels = extract_graph_features(graph, compare_to_me=True)
    return feats, labels, list(FEATURE_NAMES)
