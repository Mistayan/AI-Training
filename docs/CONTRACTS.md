# Module contracts

This file fixes the interfaces between modules, so each module can be written and tested on its own.
If an implementation needs to change a contract, the change must be agreed and written here first.

General rules for every module:

- Python ≥ 3.11, `from __future__ import annotations`, full type hints, docstrings on public API.
- `logging.getLogger(__name__)` (lazy `%s` formatting), never `print` outside CLI entry points.
- No work, prompts or network access at import time. Entry points use `if __name__ == "__main__":` or `__main__.py`.
- Errors: raise a specific exception rather than returning a sentinel, unless "nothing" is a normal outcome
  (then return `T | None` and document it). Never catch bare `except:`.
- No mutable default arguments. Prefer `dataclass`, `Enum`, `NamedTuple` over loose dicts/tuples for new types.
- Imports are absolute from the repo root (`from src.utils... import ...`, `from config import ...`).
- Tests: `pytest`, under `tests/unit/` (pure, fast, < 5 s per file) or `tests/integration/` (embedded broker).
  Run with `.venv/Scripts/python -m pytest` from the repo root. Lint with `.venv/Scripts/python -m ruff check <files>`.
- Do not modify the `pytactx/` submodule.

## Grid conventions (shared by everything)

- `x` = column, grows to the east; `y` = row, grows to the south; origin `(0, 0)` = top-left.
- `map[y][x]`: `0` = free tile, `1` = wall.
- `dir`: `0` EAST (+x), `1` NORTH (−y), `2` WEST (−x), `3` SOUTH (+y). See `src/utils/pytactx/orientation.py`
  (`Orientation`, `Orientation.from_delta(dx, dy)`, `Orientation.get_coords_delta()`).

## 1. TSP solvers — `src/utils/algo/ISolver.py` (done), `src/utils/algo/tsp/*`

```python
City = tuple[str, int, int]            # (name, x, y)
class TSPResult(NamedTuple): path: tuple[str, ...]; distance: float
class ISolver(ABC):
    exact: bool                        # class attribute: True if always optimal
    def __init__(self, cities: Sequence[City], matrix: np.ndarray | None = None) -> None  # self._matrix; Euclidean unless matrix given (symmetric, finite)
    def solve(self, start_index=0, back_to_start=False, visited: Collection[str] = ()) -> TSPResult
    @abstractmethod
    def _solve_indices(self, start: int, targets: list[int], back_to_start: bool) -> list[int]
```

Subclasses implement only `_solve_indices`: return `[start, *permutation(targets)]` minimising the open path length,
plus the closing edge `last → start` when `back_to_start`. Never append `start` at the end (the base class does).
`targets` is never empty. Read distances from `self._matrix`. Helpers: `distance_matrix`, `tour_length`.

| File | Class | Algorithm | `exact` |
|---|---|---|---|
| `tsp/bruteforce.py` | `BruteForceSolver` (keep alias `TSP = BruteForceSolver`) | permutations of `targets` only ((n−1)!), refuse `len(targets) > 10` with `ValueError` | True |
| `tsp/optimized_bruteforce.py` | `BranchAndBoundSolver` | depth-first branch and bound, admissible lower bound, initial upper bound from NN+2-opt | True |
| `tsp/held_karp.py` | `HeldKarpSolver` | Held–Karp DP over bitmasks, O(n²·2ⁿ), NumPy-vectorised, refuse `len(targets) > 20` with `ValueError` | True |
| `tsp/tsp_hamilton.py` | `HamiltonianSolver` | nearest neighbour, then 2-opt + Or-opt local search until no improvement | False |
| `tsp/Graph_resolver.py` | `ChristofidesSolver` (done) | networkx Christofides, ≤ 1.5 × optimum | False |
| `tsp/__init__.py` | `solve_tsp(cities, start_index, back_to_start, visited, matrix=None)`, `best_solver(n)` (done) | Held–Karp if `n − 1 ≤ 12`, else Hamiltonian | – |

## 2. Grid path finding — `src/utils/algo/Dijkstra.py`

```python
Coord = tuple[int, int]                # (x, y)
class NoPathError(Exception): ...      # not raised by find_path; for callers that require a path
class PathFinder:
    def __init__(self, grid: Sequence[Sequence[int | str]], blocked: Callable[[object], bool] | None = None)
        # grid[y][x]; default blocked = value in (1, "#")
    def neighbors(self, cell: Coord) -> Iterator[Coord]            # 4-connected, in bounds, not blocked
    def find_path(self, start: Coord, goal: Coord, extra_blocked: Collection[Coord] = ()) -> list[Coord] | None
        # A* with Manhattan heuristic (admissible ⇒ shortest). Returns [start, ..., goal]; [start] if start == goal;
        # None when unreachable (normal outcome). ValueError if start/goal out of bounds or goal blocked.
    def distance_map(self, start: Coord) -> dict[Coord, int]        # BFS distances to every reachable cell
    def solve(self, start: Coord, end: Coord) -> list[Coord] | None # backward-compatible alias of find_path
```

## 3. State machine — `src/utils/state_machine/{states.py,state_machine.py,__init__.py}`

`__init__.py` exports: `StateMachine, EasyStateMachine, IState, AbcState, MemoryState, BaseStateEnum,
StateMachineError, UnknownStateError, InvalidTransitionError`.

```python
StateRef = type[AbcState] | BaseStateEnum        # enum members whose value is an AbcState subclass
class BaseStateEnum(Enum): ...                   # members: NAME = SomeStateClass
class IState(ABC): handle(self, agent) -> None (abstract)
class AbcState(IState, ABC):
    transitions: ClassVar[frozenset[type[AbcState]] | None] = None   # None = may switch to any registered state
    def __init__(self, machine: StateMachine | None = None) -> None
    machine: StateMachine (property; RuntimeError if unset)
    def set_context(self, machine: StateMachine) -> None              # kept for compatibility
    def switch_state(self, state: StateRef) -> None                   # delegates to machine.set_actual_state
    def on_enter(self, agent) -> None: ...                            # default no-op
    def on_exit(self, agent) -> None: ...                             # default no-op
    @abstractmethod def handle(self, agent) -> None
class MemoryState(AbcState): wait (property), refresh(), performed()   # unchanged semantics
class StateMachineError(RuntimeError); class UnknownStateError(StateMachineError, KeyError)
class InvalidTransitionError(StateMachineError)
class StateMachine:
    def __init__(self, context: object | None = None, history_size: int = 32) -> None
    def set_context(self, context) -> None   # also runs on_enter of the current state if it never ran
    context (property)
    def add_state(self, state: AbcState) -> None        # ValueError if a state of the same class is registered
    def set_actual_state(self, state: StateRef) -> None
        # UnknownStateError if not registered; InvalidTransitionError if current.transitions forbids it.
        # Applies the transition immediately: old.on_exit(context), new.on_enter(context) (hooks only when a
        # context is set). The new state's handle() runs at the next handle() call.
    actual_state: AbcState | None (property); previous_state: AbcState | None (property)
    history: tuple[type[AbcState], ...] (property, most recent last, bounded)
    def get_state(self, state: StateRef) -> AbcState
    def handle(self) -> None       # StateMachineError if no context or no actual state; calls actual.handle(context)
class EasyStateMachine(StateMachine):
    def __init__(self, initial_state: StateRef, states: Iterable[StateRef], context: object | None = None,
                 history_size: int = 32)   # registers states (instantiating classes), then sets the initial state;
                                           # the initial state is added automatically if missing from `states`
```

Usage stays as today: `EasyStateMachine(RunnerStateEnum.ORIENTATE, [RunnerStateEnum.ORIENTATE.value, ...])`,
then `agent.set_state_machine(sm)` (which calls `sm.set_context(agent)`), and inside a state
`self.switch_state(RunnerStateEnum.DELIVER)` or `self.switch_state(DeliverState)`.

## 4. Configuration and agent layer — `config.py` (done), `src/utils/pytactx/generic_agents.py`

```python
# config.py
class ConfigError(ValueError)
@dataclass(frozen=True) class Settings: robot_id, arena, username, password, broker_address, broker_port=1883, verbosity=3
    @classmethod from_env(path=None, **overrides) -> Settings   # never prompts; ConfigError on missing keys
    def with_robot_id(self, robot_id) -> Settings
base_dir: Path; FACTORS(grid_size) -> dict
```

```python
# src/utils/pytactx/generic_agents.py
class BaseAgent(pytactx.agent.Agent):
    def __init__(self, id: str | None = None, settings: Settings | None = None, *, wait_arena: bool = True)
        # settings default Settings.from_env(); id overrides settings.robot_id; passes every Agent argument by
        # keyword (welcomePrint=False, imgOutputPath=None), so pytactx never prompts.
    def go(self, max_updates: int | None = None) -> None   # loop update() until dead, disconnected, stop() or max
    def stop(self) -> None
class StateAgent(BaseAgent):
    def set_state_machine(self, sm: StateMachine) -> None; state_machine (property)
    def _onUpdated(self, *args, **kwargs) -> None   # sm.handle() THEN super()._onUpdated(*args, **kwargs)
                                                    # (pytactx's _onUpdated flushes the request buffer)
class TargetAgent(StateAgent):
    current_target: City | None; set_target(City); add_visited(name); visited: tuple[str, ...]
    next_action (abstract property)
```

Never import `pytactx.env` (it prompts on import). Importing `pytactx.agent` is fine.

## 5. Virtual arena — `arena/` package (repo root)

Protocol (identical to pytactx / jusdeliens "ludx", JSON payloads, UTF-8):

| Topic | Direction | Payload |
|---|---|---|
| `ludx/clients/request/{arena}/{playerId}` | client → arena | dict of requests (below), sent ~every 100 ms |
| `ludx/clients/state/{arena}/{playerId}` | arena → client | player state dict (below) |
| `ludx/server/state/{arena}` | arena → all | arena state dict (below) |
| `ludx/server/request/{arena}` | client → arena | arena rule requests: accepted and ignored (logged) |

Request keys (all optional, unknown keys ignored, invalid values ignored with a warning):
`ping` (any), `x`,`y` (int: go to this tile), `dx`,`dy` (int: go to own position + delta),
`dir` (int 0–3: turn), `fire` (bool, or a list of points = fire straight), `weapon` (int, stored),
`die` (bool: suicide), `ax`,`ay` (float, ignored), `led` ([r,g,b] ints 0–255), `nExe` (any: increments nExe; content
never stored), `ruleArena`, `rulePlayer` (ignored, logged).

Player state keys (as read by `pytactx.agent.Agent`):
`clientId, playerId, robotId, team, profile, weapon, dtCreated, x, y, vx, vy, dir, ammo, life, d, range,
lastChecked, checked, checkedAt, powerUps, fire, led, info, score, rank, nFire, nHit, nCollision, nMove, nKill, nExe,
nDeath`.
- `d`: tiles to the first *player* in the line of fire within `fire_range` (stopped by walls), `0` if none.
- `range`: `{name: {x, y, dir, life, ammo, d, fire, led, team, profile}}` for every *other alive* player within
  `view_range` (Euclidean), where that entry's `d` is `round(Euclidean distance to the viewer)`.

Arena state keys: `players` (list of ids), `robots` (list, empty), `map` (list of rows), `checkpoints`
(`{"START": {x, y, i: 0}, "1": {…, i: 1}, …}`, race mode only, `{}` otherwise), `info` (str), `gridColumns`,
`gridRows`, `pause` (bool), plus `mode` and `tick` (extra keys are ignored by pytactx).

Game rules (one `tick()` every `tick_seconds`, default 0.1 s):
1. Requests received since the last tick are applied in arrival order (later values of the same key win).
2. Movement: a player with a destination moves one tile per tick along the axis with the larger remaining delta
   (x on ties). If the move direction differs from `dir`, the tick is spent turning (`dir` = move direction) and it
   moves on the next tick. A move into a wall, the border, or another player (when `players_collide`) is cancelled:
   `nCollision += 1`, destination cleared. Each successful step: `nMove += 1`.
3. Fire: while `fire` is true and `ammo > 0`, each tick: `ammo -= 1`, `nFire += 1`; ray in `dir` up to `fire_range`
   tiles, stopped by walls; the first player hit loses `fire_damage` life, `nHit += 1`. At `life <= 0` the victim
   dies (`nDeath += 1`, `fire` = false), the shooter gets `nKill += 1`, `+kill_life_bonus` life (capped) and the
   victim's ammo (capped). Dead players respawn after `respawn_ticks` on a random free tile with full life/ammo when
   `respawn` is true; otherwise they stay dead (life 0) and ignore requests.
4. Race mode: checkpoints "START", "1"…"n" on free tiles; players spawn on START. A checkpoint is checked when a
   player *moves onto* its tile (spawning on it does not count): append to `checked`, set `lastChecked`, append the
   tick to `checkedAt`. Once every checkpoint is checked, moving onto START again finishes the race: `rank` = finish
   order (1 = first), `score` = `1000 // rank`. Players do not collide in race mode.
5. Combat mode: players spawn on random free tiles; `score = 100 × nKill + 10 × nHit received by others`; `rank` by
   score. The last player alive wins when `respawn` is false.

Rule details settled while implementing the engine:
- If a request has both `x`/`y` and `dx`/`dy`, `dx`/`dy` wins. A missing `x` or `y` keeps the current coordinate; a
  missing `dx`/`dy` is 0. `dx`/`dy` is relative to the position at tick time.
- `x`/`y` outside the grid is ignored. `dx`/`dy` may point off the grid, which ends in a border collision.
- A `dir` request turns the player without using up the tick.
- A non-empty fire point list means `fire = true`, an empty one `false`; lists over 10 000 entries are ignored.
- START can be checked last: entering it checks it and finishes the race at once if every checkpoint is then checked.
  `rank` and `score` stay 0 until the race is finished.
- Combat ranking: ties share a rank (1, 2, 2, 4). Without respawn, the last survivor gets `info = "you win"`.
- `die` is a suicide with no killer. In race mode a respawn puts the player back on START.
- `dtCreated` = tick of arrival, `robotId` = `"_"`, `team`/`profile` = 0, default `led` = white, `vx`/`vy` = last step.

```python
# arena/engine.py — pure Python, no I/O, deterministic for a given seed
class Mode(str, Enum): RACE = "race"; COMBAT = "combat"
@dataclass(frozen=True) class ArenaConfig:
    name: str = "arena"; mode: Mode = Mode.COMBAT; columns: int = 30; rows: int = 30; n_checkpoints: int = 10
    wall_density: float = 0.0; seed: int | None = None; fire_range: int = 6; view_range: float = 8.0
    fire_damage: int = 10; max_life: int = 100; max_ammo: int = 100; kill_life_bonus: int = 20
    respawn: bool = False; respawn_ticks: int = 30; players_collide: bool | None = None  # None ⇒ mode default
    max_players: int = 32; tick_seconds: float = 0.1
class ArenaError(Exception); class ArenaFullError(ArenaError)
class Arena:
    def __init__(self, config: ArenaConfig = ArenaConfig()) -> None
    config, tick_count, paused (rw property), grid (tuple of tuples), checkpoints (dict)
    def add_player(self, player_id: str) -> None     # idempotent; ArenaFullError; ValueError on invalid id
    def remove_player(self, player_id: str) -> None  # KeyError if unknown
    def has_player(self, player_id: str) -> bool
    def players(self) -> tuple[str, ...]
    def handle_request(self, player_id: str, request: Mapping[str, Any]) -> None  # queues; adds unknown player
    def tick(self) -> None
    def player_state(self, player_id: str) -> dict[str, Any]   # KeyError if unknown; returns a fresh dict
    def arena_state(self) -> dict[str, Any]
    def place_player(self, player_id: str, x: int, y: int) -> None   # test helper: ValueError if not free
    def set_wall(self, x: int, y: int, wall: bool = True) -> None     # test helper
```

```python
# arena/server.py — MQTT adapter around Arena
class ArenaServer:
    def __init__(self, arena: Arena, host: str = "127.0.0.1", port: int = 1883,
                 username: str | None = None, password: str | None = None) -> None
    def start(self) -> None       # connect paho client (loop_start), subscribe, start the tick thread
    def stop(self) -> None
    def run_forever(self) -> None # start() then block until KeyboardInterrupt / stop()
# arena/broker.py
class EmbeddedBroker:            # amqtt in a background thread with its own asyncio loop
    def __init__(self, host: str = "127.0.0.1", port: int = 1883) -> None   # accepts any username/password
    def start(self, timeout: float = 5.0) -> None; def stop(self) -> None; context manager
# arena/__main__.py — CLI: python -m arena [--mode race|combat] [--arena NAME] [--host] [--port]
#   [--embedded-broker] [--columns] [--rows] [--checkpoints] [--walls] [--seed] [--tick] [--respawn]
#   [--dummies N] [--render] [--gui]
# arena/viewer.py — read-only MQTT Tkinter viewer:
#   ArenaStateStore, ArenaSubscriber, ArenaViewerApp, ViewerSettings, resolve_settings, CLI python -m arena.viewer
```

## 6. Combat decision model — `src/bot_de_combat/training.py`

```python
class Decision(str, Enum): FLEE = "flee"; ATTACK = "attack"; OPPORTUNITY = "opportunity"; IGNORE = "ignore"
def fear_factor(me: Mapping[str, Any], enemy: Mapping[str, Any], grid_size: int = 30) -> float   # in [0, 1]
def heuristic_decision(me: Mapping[str, Any], enemy: Mapping[str, Any], grid_size: int = 30) -> Decision
def features(me: Mapping[str, Any], enemy: Mapping[str, Any]) -> list[float]   # fixed order, documented
def generate_dataset(n_samples: int, grid_size: int = 30, seed: int | None = None) -> tuple[np.ndarray, np.ndarray]
class DecisionModel:
    def __init__(self, pipeline: sklearn.pipeline.Pipeline, grid_size: int = 30) -> None
    @classmethod def train(cls, kind: Literal["svm", "mlp"] = "mlp", n_samples=5000, grid_size=30, seed=42) -> DecisionModel
    def decide(self, me: Mapping[str, Any], enemy: Mapping[str, Any]) -> Decision
    def evaluate(self, X, y) -> dict[str, Any]       # accuracy, confusion matrix, per-class report
    def save(self, path: str | os.PathLike[str]) -> None
    @classmethod def load(cls, path) -> DecisionModel   # joblib; FileNotFoundError if missing
# CLI: python -m src.bot_de_combat.training --model mlp --samples 5000 --out models/decision.joblib
```

`me` / `enemy` mappings use the arena keys: `x, y, life, ammo, dir` (enemy entries from the player `range`).
