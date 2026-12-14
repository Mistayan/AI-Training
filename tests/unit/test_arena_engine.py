"""Unit tests of the pure virtual-arena engine (arena/engine.py)."""

from __future__ import annotations

import json
import random
from collections import deque

import pytest

from arena import Arena, ArenaConfig, ArenaError, ArenaFullError, Mode

PLAYER_KEYS = {
    "clientId", "playerId", "robotId", "team", "profile", "weapon", "dtCreated", "x", "y", "vx", "vy", "dir",
    "ammo", "life", "d", "range", "lastChecked", "checked", "checkedAt", "powerUps", "fire", "led", "info",
    "score", "rank", "nFire", "nHit", "nCollision", "nMove", "nKill", "nExe", "nDeath",
}  # fmt: skip
ARENA_KEYS = {"players", "robots", "map", "checkpoints", "info", "gridColumns", "gridRows", "pause", "mode", "tick"}
RANGE_KEYS = {"x", "y", "dir", "life", "ammo", "d", "fire", "led", "team", "profile"}


def combat(**kwargs) -> Arena:
    cfg = {"mode": Mode.COMBAT, "columns": 10, "rows": 10, "seed": 1, **kwargs}
    return Arena(ArenaConfig(**cfg))


def race(**kwargs) -> Arena:
    cfg = {"mode": Mode.RACE, "columns": 12, "rows": 12, "seed": 3, "n_checkpoints": 3, **kwargs}
    return Arena(ArenaConfig(**cfg))


def ticks(arena: Arena, n: int) -> None:
    for _ in range(n):
        arena.tick()


def pos(arena: Arena, pid: str) -> tuple[int, int]:
    s = arena.player_state(pid)
    return s["x"], s["y"]


def walk_to(arena: Arena, pid: str, x: int, y: int, max_ticks: int = 200) -> None:
    """Send the destination once and tick until reached (open map, no obstacle on the L path)."""
    arena.handle_request(pid, {"x": x, "y": y})
    for _ in range(max_ticks):
        arena.tick()
        if pos(arena, pid) == (x, y):
            return
    raise AssertionError(f"{pid} did not reach {(x, y)}, at {pos(arena, pid)}")


# ---------------------------------------------------------------------- movement
def test_move_turns_first_then_one_tile_per_tick():
    a = combat()
    a.add_player("p")
    a.place_player("p", 2, 2)
    a.handle_request("p", {"dir": 0})
    a.tick()
    a.handle_request("p", {"x": 5, "y": 3})  # larger delta on x: east, already facing east
    a.tick()
    assert pos(a, "p") == (3, 2)
    a.tick()
    a.tick()
    assert pos(a, "p") == (5, 2)
    a.tick()  # turning south costs a tick
    s = a.player_state("p")
    assert (s["x"], s["y"], s["dir"]) == (5, 2, 3)
    a.tick()
    s = a.player_state("p")
    assert (s["x"], s["y"], s["nMove"]) == (5, 3, 4)
    a.tick()  # destination reached and cleared: no more movement
    assert pos(a, "p") == (5, 3)


def test_ties_move_on_x_axis():
    a = combat()
    a.add_player("p")
    a.place_player("p", 2, 2)
    a.handle_request("p", {"dir": 0, "x": 4, "y": 4})
    a.tick()
    assert pos(a, "p") == (3, 2)


def test_relative_move_dx_dy():
    a = combat()
    a.add_player("p")
    a.place_player("p", 5, 5)
    a.handle_request("p", {"dir": 2, "dx": -2, "dy": 0})
    ticks(a, 2)
    assert pos(a, "p") == (3, 5)
    a.handle_request("p", {"dx": 0, "dy": -1})
    ticks(a, 2)  # turn north, then move
    assert pos(a, "p") == (3, 4)
    assert a.player_state("p")["dir"] == 1


def test_later_request_wins_and_partial_xy():
    a = combat()
    a.add_player("p")
    a.place_player("p", 5, 5)
    a.handle_request("p", {"dir": 0, "x": 9, "y": 5})
    a.handle_request("p", {"x": 6})  # y kept from the earlier request
    ticks(a, 3)
    assert pos(a, "p") == (6, 5)


def test_collision_with_wall_border_and_player():
    a = combat()
    a.add_player("p")
    a.place_player("p", 1, 1)
    a.set_wall(2, 1)
    a.handle_request("p", {"dir": 0, "x": 4, "y": 1})
    a.tick()
    s = a.player_state("p")
    assert (s["x"], s["y"], s["nCollision"]) == (1, 1, 1)
    a.tick()  # destination was cleared: no new collision
    assert a.player_state("p")["nCollision"] == 1

    a.place_player("p", 0, 0)
    a.handle_request("p", {"dir": 2, "dx": -3})
    a.tick()
    assert a.player_state("p")["nCollision"] == 2
    assert pos(a, "p") == (0, 0)

    a.add_player("q")
    a.place_player("q", 5, 5)
    a.place_player("p", 4, 5)
    a.handle_request("p", {"dir": 0, "x": 7, "y": 5})
    a.tick()
    assert a.player_state("p")["nCollision"] == 3
    assert pos(a, "p") == (4, 5)


def test_place_player_refuses_wall_and_occupied_tile():
    a = combat()
    a.add_player("p")
    a.add_player("q")
    a.place_player("q", 3, 3)
    a.set_wall(4, 4)
    with pytest.raises(ValueError):
        a.place_player("p", 4, 4)
    with pytest.raises(ValueError):
        a.place_player("p", 3, 3)
    with pytest.raises(ValueError):
        a.place_player("p", 10, 0)
    with pytest.raises(ValueError):
        a.set_wall(3, 3)


# ---------------------------------------------------------------------- race
def test_race_spawn_on_start_does_not_check_it_but_return_does():
    a = race()
    start = a.checkpoints["START"]
    a.add_player("p")
    s = a.player_state("p")
    assert (s["x"], s["y"]) == (start["x"], start["y"])
    assert s["checked"] == []
    a.tick()
    assert a.player_state("p")["checked"] == []


def _open_race(n: int = 3) -> Arena:
    return race(n_checkpoints=n, wall_density=0.0)


def test_race_step_off_and_back_checks_start():
    a = _open_race()
    a.add_player("p")
    sx, sy = pos(a, "p")
    nx = sx + 1 if sx + 1 < 12 else sx - 1
    occupied = {(c["x"], c["y"]) for c in a.checkpoints.values()}
    if (nx, sy) in occupied:
        pytest.skip("neighbour tile is a checkpoint for this seed")
    walk_to(a, "p", nx, sy)
    assert a.player_state("p")["checked"] == []
    walk_to(a, "p", sx, sy)
    s = a.player_state("p")
    assert s["checked"] == ["START"]
    assert s["lastChecked"] == "START"
    assert s["checkedAt"] == [a.tick_count]


def _run_race(a: Arena, pid: str) -> None:
    for name in ["1", "2", "3", "START"]:
        c = a.checkpoints[name]
        # Crossing another checkpoint on the way just checks it earlier.
        walk_to(a, pid, c["x"], c["y"])


def test_full_race_finishes_with_rank_and_score_and_two_players_ranked():
    a = _open_race()
    a.add_player("p")
    a.add_player("q")
    _run_race(a, "p")
    s = a.player_state("p")
    assert set(s["checked"]) == {"START", "1", "2", "3"}
    assert len(s["checkedAt"]) == 4
    assert s["rank"] == 1
    assert s["score"] == 1000
    assert "rank 1" in s["info"]
    assert a.player_state("q")["rank"] == 0
    _run_race(a, "q")
    q = a.player_state("q")
    assert (q["rank"], q["score"]) == (2, 500)
    assert a.player_state("p")["rank"] == 1


def test_race_players_do_not_collide_and_share_start():
    a = _open_race()
    a.add_player("p")
    a.add_player("q")
    assert pos(a, "p") == pos(a, "q")


def test_race_checkpoints_distinct_free_and_named():
    for seed in range(5):
        a = race(seed=seed, n_checkpoints=8, wall_density=0.3)
        cps = a.checkpoints
        assert list(cps) == ["START"] + [str(i) for i in range(1, 9)]
        assert [c["i"] for c in cps.values()] == list(range(9))
        tiles = {(c["x"], c["y"]) for c in cps.values()}
        assert len(tiles) == 9
        assert all(a.grid[y][x] == 0 for x, y in tiles)


# ---------------------------------------------------------------------- combat
def _duel(**kwargs) -> Arena:
    a = combat(**kwargs)
    a.add_player("s")
    a.add_player("t")
    a.place_player("s", 1, 5)
    a.place_player("t", 4, 5)
    a.handle_request("s", {"dir": 0})
    a.tick()
    return a


def test_fire_hits_first_player_in_line_and_uses_ammo():
    a = _duel()
    a.add_player("u")
    a.place_player("u", 6, 5)  # behind t
    a.handle_request("s", {"fire": True})
    a.tick()
    s, t, u = (a.player_state(p) for p in "stu")
    assert s["ammo"] == 99 and s["nFire"] == 1 and s["nHit"] == 1
    assert t["life"] == 90
    assert u["life"] == 100
    assert s["d"] == 3
    a.handle_request("s", {"fire": False})
    a.tick()
    assert a.player_state("s")["ammo"] == 99


def test_fire_out_of_range_and_blocked_by_wall():
    a = _duel(fire_range=2)
    a.handle_request("s", {"fire": True})
    a.tick()
    assert a.player_state("t")["life"] == 100
    assert a.player_state("s")["d"] == 0
    assert a.player_state("s")["ammo"] == 99

    b = _duel()
    b.set_wall(3, 5)
    b.handle_request("s", {"fire": [[2, 5], [3, 5]]})  # a fire path counts as "fire straight"
    b.tick()
    assert b.player_state("t")["life"] == 100
    assert b.player_state("s")["d"] == 0
    assert b.player_state("s")["nFire"] == 1


def test_no_fire_without_ammo():
    a = _duel(max_ammo=2)
    a.handle_request("s", {"fire": True})
    ticks(a, 5)
    s = a.player_state("s")
    assert s["ammo"] == 0 and s["nFire"] == 2
    assert a.player_state("t")["life"] == 80


def test_kill_rewards_shooter_and_dead_player_stays_dead():
    a = _duel(fire_damage=40, kill_life_bonus=20, max_ammo=50)
    a.handle_request("t", {"fire": True, "dir": 2})  # t shoots back once to lower s's life
    a.handle_request("s", {"fire": True})
    a.tick()  # s fires first (join order): t 60, s 60
    a.handle_request("t", {"fire": False})
    ticks(a, 2)  # t: 20, then dead
    s, t = a.player_state("s"), a.player_state("t")
    assert t["life"] == 0 and t["nDeath"] == 1 and t["fire"] is False
    assert "killed by s" in t["info"]
    assert s["nKill"] == 1
    assert s["life"] == 80  # 60 + 20
    assert s["ammo"] == 50  # 47 + t's 49 ammo, capped
    assert s["score"] == 100 + 3 * 10
    assert s["rank"] == 1 and t["rank"] == 2
    assert "s wins" in a.arena_state()["info"]
    assert "t" not in s["range"]
    # no respawn: t stays dead and ignores requests
    a.handle_request("t", {"x": 8, "y": 8, "fire": True})
    ticks(a, 50)
    t = a.player_state("t")
    assert t["life"] == 0 and (t["x"], t["y"]) == (4, 5) and t["nFire"] == 1


def test_die_and_respawn_after_respawn_ticks():
    a = combat(respawn=True, respawn_ticks=5)
    a.add_player("p")
    a.handle_request("p", {"die": True})
    a.tick()
    s = a.player_state("p")
    assert s["life"] == 0 and s["nDeath"] == 1
    ticks(a, 4)
    assert a.player_state("p")["life"] == 0
    a.tick()
    s = a.player_state("p")
    assert s["life"] == 100 and s["ammo"] == 100
    assert a.grid[s["y"]][s["x"]] == 0


def test_range_contents():
    a = combat(view_range=3.0)
    for pid in "abc":
        a.add_player(pid)
    a.place_player("a", 0, 0)
    a.place_player("b", 2, 2)  # 2.83 -> in range, d = 3
    a.place_player("c", 3, 3)  # 4.24 -> out of range
    rng = a.player_state("a")["range"]
    assert set(rng) == {"b"}
    assert set(rng["b"]) == RANGE_KEYS
    assert rng["b"]["d"] == 3
    assert (rng["b"]["x"], rng["b"]["y"]) == (2, 2)
    assert set(a.player_state("b")["range"]) == {"a", "c"}


# ---------------------------------------------------------------------- state
def test_state_dicts_have_all_keys_and_round_trip_json():
    for a in (race(), combat()):
        a.add_player("p")
        a.add_player("q")
        a.handle_request("p", {"led": [1, 2, 3], "nExe": "source code", "weapon": 2})
        a.tick()
        ps = a.player_state("p")
        assert set(ps) == PLAYER_KEYS
        assert json.loads(json.dumps(ps)) == ps
        assert ps["led"] == [1, 2, 3] and ps["nExe"] == 1 and ps["weapon"] == 2
        st = a.arena_state()
        assert set(st) == ARENA_KEYS
        assert json.loads(json.dumps(st)) == st
        assert st["players"] == ["p", "q"]
        assert st["gridColumns"] == len(st["map"][0]) and st["gridRows"] == len(st["map"])
    assert combat().arena_state()["checkpoints"] == {}


def test_state_is_a_fresh_copy():
    a = race()
    a.add_player("p")
    st = a.arena_state()
    st["map"][0][0] = 7
    st["checkpoints"]["START"]["x"] = -1
    assert a.arena_state()["map"][0][0] != 7
    assert a.checkpoints["START"]["x"] != -1


def test_pause_queues_requests():
    a = combat()
    a.add_player("p")
    a.place_player("p", 2, 2)
    a.paused = True
    a.handle_request("p", {"dir": 0, "x": 3, "y": 2})
    ticks(a, 3)
    assert pos(a, "p") == (2, 2) and a.tick_count == 0
    assert a.arena_state()["pause"] is True
    a.paused = False
    a.tick()
    assert pos(a, "p") == (3, 2)


# ---------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "request_",
    [
        {"x": True, "y": False},
        {"x": 3.0, "y": 2},
        {"x": -1, "y": 2},
        {"x": 10**30, "y": 2},
        {"x": "3", "y": "2"},
        {"dx": float("nan")},
        {"dx": 10**9},
        {"dir": 4},
        {"dir": True},
        {"fire": 1},
        {"fire": list(range(20_000))},
        {"led": [1, 2]},
        {"led": [1, 2, 256]},
        {"led": [True, 0, 0]},
        {"die": 1},
        {"weapon": "x"},
    ],
)
def test_invalid_values_are_ignored(request_):
    a = combat()
    a.add_player("p")
    a.place_player("p", 2, 2)
    before = a.player_state("p")
    a.handle_request("p", request_)
    ticks(a, 3)
    after = a.player_state("p")
    for key in ("x", "y", "dir", "fire", "led", "life", "weapon", "nFire"):
        assert after[key] == before[key], key


def test_fuzz_garbage_requests_never_raise():
    rnd = random.Random(1234)
    keys = ["x", "y", "dx", "dy", "dir", "fire", "weapon", "die", "led", "nExe", "ping", "ax", "ay", "ruleArena",
            "rulePlayer", "junk"]  # fmt: skip
    values = [None, True, False, 0, 1, -1, 3, 2**64, -(2**64), 1.5, float("nan"), float("inf"), "", "x", [], [1, 2, 3],
              [256, 0, 0], {"a": 1}, [[1, 2]], list(range(50))]  # fmt: skip
    a = combat(respawn=True, respawn_ticks=3, wall_density=0.2)
    ids = ["a", "b", "c", "bad/id", "", "x" * 40, "+", "#", None, 42]
    for _ in range(400):
        pid = rnd.choice(ids)
        req = {rnd.choice(keys): rnd.choice(values) for _ in range(rnd.randint(0, 5))}
        a.handle_request(pid, req if rnd.random() > 0.05 else rnd.choice(values))  # type: ignore[arg-type]
        if rnd.random() < 0.3:
            a.tick()
    for pid in a.players():
        json.dumps(a.player_state(pid))
    json.dumps(a.arena_state())
    assert set(a.players()) <= {"a", "b", "c"}


@pytest.mark.parametrize("bad", ["", "x" * 33, "a/b", "a+b", "a#", "é", "a b", "a\n", None, 7])
def test_invalid_ids_refused(bad):
    a = combat()
    with pytest.raises(ValueError):
        a.add_player(bad)  # type: ignore[arg-type]
    a.handle_request(bad, {"x": 1})  # type: ignore[arg-type]
    assert a.players() == ()


def test_max_players_and_idempotent_add_and_remove():
    a = combat(max_players=2)
    a.add_player("a")
    a.add_player("a")
    a.add_player("b")
    with pytest.raises(ArenaFullError):
        a.add_player("c")
    a.handle_request("c", {"x": 1})  # logged, not raised
    assert a.players() == ("a", "b")
    a.remove_player("a")
    assert not a.has_player("a")
    with pytest.raises(KeyError):
        a.remove_player("a")
    with pytest.raises(KeyError):
        a.player_state("a")
    a.handle_request("c", {})
    assert a.players() == ("b", "c")


# ---------------------------------------------------------------------- map
def _connected(grid) -> bool:
    free = {(x, y) for y, row in enumerate(grid) for x, v in enumerate(row) if v == 0}
    if not free:
        return False
    start = next(iter(free))
    seen = {start}
    queue = deque([start])
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if (nx, ny) in free and (nx, ny) not in seen:
                seen.add((nx, ny))
                queue.append((nx, ny))
    return seen == free


@pytest.mark.parametrize("seed", range(8))
def test_map_connectivity_with_walls(seed):
    for mode in (Mode.RACE, Mode.COMBAT):
        a = Arena(ArenaConfig(mode=mode, columns=30, rows=20, wall_density=0.3, seed=seed))
        assert _connected(a.grid)
        walls = sum(map(sum, a.grid))
        assert walls > 0.2 * 30 * 20


def test_determinism_same_seed_same_map():
    cfg = ArenaConfig(mode=Mode.RACE, wall_density=0.3, seed=42)
    a, b = Arena(cfg), Arena(cfg)
    assert a.grid == b.grid and a.checkpoints == b.checkpoints
    c = Arena(ArenaConfig(mode=Mode.RACE, wall_density=0.3, seed=43))
    assert c.grid != a.grid
    x, y = Arena(ArenaConfig(seed=5, wall_density=0.1)), Arena(ArenaConfig(seed=5, wall_density=0.1))
    for pid in "abc":
        x.add_player(pid)
        y.add_player(pid)
    assert [x.player_state(p) for p in "abc"] == [y.player_state(p) for p in "abc"]


def test_config_validation():
    with pytest.raises(ValueError):
        ArenaConfig(columns=0)
    with pytest.raises(ValueError):
        ArenaConfig(name="a/b")
    with pytest.raises(ValueError):
        ArenaConfig(wall_density=float("nan"))
    assert ArenaConfig(mode="race").mode is Mode.RACE  # type: ignore[arg-type]
    with pytest.raises(ArenaError):
        Arena(ArenaConfig(mode=Mode.RACE, columns=2, rows=2, n_checkpoints=10))


def test_spawn_protection_blocks_damage_until_it_expires_or_the_player_fires() -> None:
    arena = Arena(ArenaConfig(mode=Mode.COMBAT, columns=10, rows=3, seed=1, spawn_protection_ticks=3))
    arena.add_player("shooter")
    arena.add_player("target")
    arena.place_player("shooter", 0, 1)
    arena.place_player("target", 3, 1)
    assert arena.player_state("target")["powerUps"]["shield"][1] == 3
    arena.handle_request("shooter", {"dir": 0, "fire": True})
    arena.tick()  # the shooter fires (losing its own shield), the target is still protected
    assert arena.player_state("target")["life"] == 100
    assert arena.player_state("shooter")["powerUps"] == {}
    for _ in range(3):
        arena.tick()
    assert arena.player_state("target")["life"] < 100
    assert arena.player_state("target")["powerUps"] == {}


def test_dummy_reacts_after_its_reaction_delay() -> None:
    from arena.dummies import DummyBot

    arena = Arena(ArenaConfig(mode=Mode.COMBAT, columns=10, rows=3, seed=1))
    arena.add_player("dummy")
    arena.add_player("enemy")
    arena.place_player("dummy", 0, 1)
    arena.place_player("enemy", 3, 1)
    dummy = DummyBot("dummy", seed=1, move_chance=0.0, reaction_ticks=2)
    assert dummy.decide(arena) == {}  # 1st tick in sight: still reacting
    assert dummy.decide(arena) == {}  # 2nd tick
    assert dummy.decide(arena)["fire"] is True


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_simultaneous_lethal_shots_kill_both_whatever_the_join_order(order: tuple[str, str]) -> None:
    arena = Arena(ArenaConfig(mode=Mode.COMBAT, columns=6, rows=1, seed=1, fire_damage=100))
    for pid in order:
        arena.add_player(pid)
    arena.place_player("a", 0, 0)
    arena.place_player("b", 3, 0)
    arena.handle_request("a", {"dir": 0, "fire": True})
    arena.handle_request("b", {"dir": 2, "fire": True})
    arena.tick()
    a, b = arena.player_state("a"), arena.player_state("b")
    assert a["life"] == 0 and b["life"] == 0
    assert a["nKill"] == 1 and b["nKill"] == 1


def test_dead_player_cannot_rejoin_after_removal_without_respawn() -> None:
    arena = Arena(ArenaConfig(mode=Mode.COMBAT, columns=6, rows=3, seed=1))
    arena.add_player("ghost")
    arena.handle_request("ghost", {"die": True})
    arena.tick()
    arena.remove_player("ghost")
    arena.handle_request("ghost", {"ping": True})  # e.g. after the server's idle timeout
    assert not arena.has_player("ghost")
    with pytest.raises(ArenaError):
        arena.add_player("ghost")
