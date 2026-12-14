# Algorithms, Architecture & Known Limitations

Technical design notes for each component in the repository: what problem it solves, how it works, how the class hierarchy fits together, and what limitations remain.

---

## Architecture

```mermaid
classDiagram
    Agent <|-- BaseAgent
    BaseAgent <|-- StateAgent
    StateAgent <|-- TargetAgent
    TargetAgent <|-- RunnerAgent
    RunnerAgent <|-- SmartRunner
    StateAgent <|-- FighterAgent
    StateAgent --o StateMachine
    StateMachine --* AbcState
    SmartRunner ..> ISolver : route
    RunnerAgent ..> PathFinder : legs
    FighterAgent ..> PathFinder : moves
    FighterAgent ..> DecisionModel : decide
    ISolver <|-- HeldKarpSolver
    ISolver <|-- BranchAndBoundSolver
    ISolver <|-- BruteForceSolver
    ISolver <|-- HamiltonianSolver
    ISolver <|-- ChristofidesSolver
    class Agent {
        <<pytactx>>
        x, y, dir, life, ammo, range
        moveTowards(x, y)
        lookAt(dir)
        fire(enable)
        update()
    }
    class StateMachine {
        add_state(state)
        set_actual_state(ref)
        handle()
    }
    class AbcState {
        on_enter(agent)
        on_exit(agent)
        handle(agent)
        switch_state(ref)
    }
```

---

## Shared building blocks

### Organising behaviours: finite state machine (State pattern)

**Problem:** a bot switches between very different behaviours (move, turn, get unstuck, flee, chase...). One large `if/else` block grows with every idea and hides transitions.

**Solution:** a finite state machine ([src/utils/state_machine](../../src/utils/state_machine)). Each behaviour is an `AbcState` with a `handle(agent)` method and triggers transitions via `switch_state(...)`.

- Keeps one instance per exact state class in a dictionary (O(1) lookup), referenced by class or `BaseStateEnum` member.
- Raises `UnknownStateError` for an unregistered target and `InvalidTransitionError` when a state's `transitions` whitelist forbids the switch.
- Runs `on_exit` / `on_enter` hooks on every transition and maintains a bounded transition history and `previous_state`.
- `StateAgent._onUpdated` runs `sm.handle()` *before* `pytactx` flushes the request buffer, so orders computed on the current update are transmitted immediately.

### Distances: computed once, Euclidean or on the grid

Every TSP solver receives the cities once and computes the full symmetric distance matrix with a vectorised NumPy operation, or accepts a custom matrix (the race bot passes exact BFS grid-walking distances).

### Grid path finding: A*

**Problem:** navigate around `#` / `1` walls on a 4-connected grid.

**Solution:** `PathFinder.find_path` ([Dijkstra.py](../../src/utils/algo/Dijkstra.py)) runs A* with Manhattan distance as an admissible heuristic, using a binary heap with lazy deletion in O(V log V). Dynamic obstacles (such as other bots) can be passed via `extra_blocked`. `PathFinder.distance_map` computes BFS distances from one cell to every reachable tile, which the race bot uses to build its pairwise checkpoint cost matrix.

### Measuring performance

The `@measure_perf` decorator ([metrics.py](../../src/utils/metrics.py)) logs runtime (`perf_counter`) and peak memory (`tracemalloc`).

---

## Virtual arena & live viewer ([arena](../../arena))

**Problem:** the original jusdeliens server is offline, making local play, testing, and debugging impossible.

**Solution:** a local virtual arena speaking the exact `"ludx"` MQTT protocol so the unmodified `pytactx` client plays seamlessly:

- **`engine.py`** — deterministic pure-Python simulation for a fixed `seed`: 1 tile/tick movement, 1 tick to change facing, collisions, straight-line ray firing blocked by walls, kills with life/ammo pickup, optional respawn, spawn protection (until expiry or firing), and race checkpoints. Random walls keep all free tiles in one connected component (checked with BFS).
- **`server.py`** — thread-safe MQTT adapter (`ArenaServer`) locking `Arena`, running a drift-corrected tick thread, capping request payloads (64 KiB) and per-player rate (`50 req/s`), idle-expiring inactive clients, and publishing both `ludx/server/state/{arena}` and `ludx/clients/state/{arena}/{playerId}` (including server-driven dummies).
- **`broker.py`** — in-process `amqtt` broker bound to `127.0.0.1` by default for single-command local runs and integration tests.
- **`dummies.py`** — server-side opponents with a 2-tick alignment reaction delay so face-offs with networked bots stay fair.
- **`viewer.py`** — read-only Tkinter + `paho-mqtt` GUI (`ArenaStateStore`, `ArenaSubscriber`, `ArenaViewerApp`): O(1) cached static map layer (beveled walls, checkerboard floor, coordinate ticks), fading tapered trails, clipped vision circle, 3-layer laser beams with impact sparks, shield halos, click-to-inspect HUD, status-coloured leaderboard, and colour-coded event log. Untrusted state payloads are bounded (`MAX_STATE_PAYLOAD_BYTES`, `MAX_PLAYERS`, `MAX_CHECKPOINTS`, `MAX_INFO_LEN`, `MAX_CHECKED_LEN`).

---

## Race bot ([src/bot_de_course](../../src/bot_de_course))

The map (30×30 by default) holds walls and checkpoints (10 by default besides `START`). The bot spawns on `START`, visits every checkpoint once, and returns to `START`. See also [reflections.md](../../src/bot_de_course/reflections.md).

### 1. Checkpoint visiting order (Travelling Salesman Problem)

All solvers implement `ISolver` ([ISolver.py](../../src/utils/algo/ISolver.py)) and accept custom distance matrices:

| Solver | Algorithm | Exact | Practical size |
|---|---|---|---|
| `HeldKarpSolver` ([held_karp.py](../../src/utils/algo/tsp/held_karp.py)) | Bitmask dynamic programming, O(n²·2ⁿ) vectorised with NumPy | Yes | Up to ~20 cities |
| `BranchAndBoundSolver` ([optimized_bruteforce.py](../../src/utils/algo/tsp/optimized_bruteforce.py)) | Depth-first branch & bound with MST lower bound, seeded with NN + 2-opt | Yes | Up to ~25 cities |
| `BruteForceSolver` ([bruteforce.py](../../src/utils/algo/tsp/bruteforce.py)) | Permutations of `targets` only ((n−1)!), deduplicating reversed closed tours | Yes | Up to 11 cities (test reference) |
| `HamiltonianSolver` ([tsp_hamilton.py](../../src/utils/algo/tsp/tsp_hamilton.py)) | Nearest neighbour + 2-opt and Or-opt local search with O(1) delta evaluation | No | Hundreds of cities |
| `ChristofidesSolver` ([Graph_resolver.py](../../src/utils/algo/tsp/Graph_resolver.py)) | networkx Christofides heuristic (≤ 1.5 × optimum) | No | Hundreds of cities |

`solve_tsp` ([tsp/\_\_init\_\_.py](../../src/utils/algo/tsp/__init__.py)) uses `HeldKarpSolver` up to 13 checkpoints and `HamiltonianSolver` beyond.

### 2. Real grid distances vs. Euclidean distance

One BFS (`PathFinder.distance_map`) per checkpoint computes exact walking distances around walls. `UnreachableCheckpointError` is raised if any checkpoint is disconnected.

### 3. Combined turns along straight legs

Among shortest A* paths, the bot prefers paths with the fewest turns and sends `dir` together with `moveTowards` (`TurnMode.COMBINED`), because explicit `dir` requests are free while implicit arena turns cost a tick per corner.

### 4. Progress & `UNSTUCK` handling

The bot reads `checked` from the server (automatically skipping checkpoints crossed in passing), replans if `nCollision` increases or progress stalls, and uses `UNSTUCK` to step off `START` and re-enter when `START` has not been counted yet.

---

## Combat bot ([src/bot_de_combat](../../src/bot_de_combat))

### 1. Fear factor (`fear_factor` in [training.py](../../src/bot_de_combat/training.py))

```
fear        = enemy_power × exposure × resilience
enemy_power = 0.5 × enemy_life/100 + 0.5 × enemy_ammo/100
exposure    = 0.3 + 0.4 × exp(−distance / 6) + 0.3 × line_of_fire
resilience  = 1 − 0.5 × (0.5 × my_life/100 + 0.5 × my_ammo/100)
```

`line_of_fire` is `0.6` when aligned within firing range with ammo, and `1.0` if the enemy is also facing us.

### 2. Heuristic & supervised decision model

See [docs/training/README.md](../training/README.md) for the exact 6-rule oracle (`heuristic_decision`), the 11 features, and `DecisionModel` (`MLPClassifier` / `SVC`) training pipeline.

### 3. Behaviours ([Behavior.py](../../src/bot_de_combat/behavior/Behavior.py))

Priority order per update: `FLEE` (low life or high fear) → `DODGE` (losing shoot-out while enemy faces us) → `PURSUIT` (`ATTACK` then `OPPORTUNITY`) → `PATROL` / `ASSIST`.

| State | Behaviour |
|---|---|
| `PATROL` | Walks A* between waypoints or random reachable tiles. |
| `PURSUIT` | Moves with A* to the closest unblocked firing tile aligned with the target, faces it, and fires only when `d` confirms an unblocked target and no friend is in the line of fire. |
| `FLEE` | Moves toward the safest reachable tile (minimising danger sum + path tie-break), staying calm for 10 updates before leaving `FLEE`. |
| `DODGE` | Steps perpendicular to the threatening enemy's line of fire. |
| `SEARCH` | Briefly explores around the last known enemy coordinates before returning to idle. |
| `ASSIST` | Follows a named friend within `ASSIST_DISTANCE` (2 Manhattan tiles). |

### 4. Kernel density heat map

`graph_heat_map` ([src/utils/plt/graphs.py](../../src/utils/plt/graphs.py)) plots a Silverman-bandwidth KDE weighted by fear factor to inspect danger concentration visually.

---

## Camera obstacle detection ([src/images recognition](../../src/images%20recognition))

Uses central-difference saturation gradients in [detectobstacle.py](../../src/images%20recognition/detectobstacle.py) (`mean`, `variance`) and a scaled linear SVM trained on CSV recordings (`0` = clear, `1` = obstacle). Requires a reachable legacy camera server.

---

## Known limitations

- Beyond 13 checkpoints, `HamiltonianSolver` finds a strong local optimum rather than a guaranteed global optimum.
- `DecisionModel` imitates `heuristic_decision` rather than learning directly from multi-agent self-play / RL on the arena.
- Against multiple aggressive bots simultaneously, a low-life combat bot can cycle between `FLEE` and `PATROL` until another bot engages.
- `src/bot_de_combat/behavior_correction` is archived teacher reference material and left untouched.
- **Security:** the local virtual arena has no authentication or client isolation—any MQTT client can publish requests under another player ID or spoof states. It binds to `127.0.0.1` by default; only expose it on a trusted network.
