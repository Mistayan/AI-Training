# AI TRAINING

Bots for the [pytactx](https://github.com/jusdeliens/pytactx) arena (Python Tactic Matrix, by jusdeliens), and a
local virtual arena to run them now that the original server is offline.

| Exercise | Entry point | Main source |
|---|---|---|
| Virtual arena (MQTT server reproducing the original game) | `python -m arena` | [arena](arena) |
| Race bot: visit every checkpoint and come back to START, as fast as possible | [race.py](race.py) | [src/bot_de_course](src/bot_de_course) |
| Combat bot: battle royale, last one standing | [run_pytactx_bot.py](run_pytactx_bot.py) | [src/bot_de_combat](src/bot_de_combat) |
| Decision model of the combat bot (training) | `python -m src.bot_de_combat.training` | [training.py](src/bot_de_combat/training.py) |
| Obstacle detection from a camera feed | [detectobstacle.py](src/images%20recognition/detectobstacle.py) | [src/images recognition](src/images%20recognition) |

See [Algorithms used, problem by problem](#algorithms-used-problem-by-problem) for the issues met in each exercise
and the algorithm chosen to solve them.

## ⚙️ Setup

Python 3.11 or newer.

```bash
git clone --recurse-submodules https://github.com/Mistayan/AI-Training
cd AI-Training
git submodule update --init --recursive   # if you cloned without --recurse-submodules
python -m venv .venv
.venv/Scripts/activate                    # Windows; on Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pip install pytest ruff                   # for the tests and the linter
```

The bots read their connection settings from a `.env` file at the repository root (environment variables with the
same names take precedence). Nothing is ever asked interactively: a missing value stops the bot with an error that
lists what is missing.

```.env
# The name of your player, 1 to 32 characters
ROBOTID         = my-bot
# The name of the arena to join
ARENA           = arena
# Broker credentials (the virtual arena accepts any value)
USERNAME        = me
PASSWORD        = secret
# Broker address and port
BROKERADDRESS   = 127.0.0.1
BROKERPORT      = 1883
# Verbosity from 0 (no log) to 4 (debug)
VERBOSITY       = 3
```

## 🎮 Play locally

The original jusdeliens server is down, so the repository ships a virtual arena that speaks the same MQTT protocol
(topics `ludx/...`, same JSON keys). The unmodified pytactx client connects to it, so the bots run without changes.
See [arena/README.md](arena/README.md) for every option, the protocol and the rules.

```bash
# Terminal 1: a race arena with an embedded broker on 127.0.0.1:1883
python -m arena --embedded-broker --mode race --checkpoints 8 --walls 0.2 --seed 3 -v

# Terminal 2: the race bot (use the values printed by the arena in .env)
python race.py --solver auto
```

```bash
# Terminal 1: a combat arena with two built-in opponents
python -m arena --embedded-broker --mode combat --columns 12 --rows 12 --dummies 2 -v

# Terminal 2: the combat bot (or --count 3 to start three allied bots)
python run_pytactx_bot.py -v
```

Docker: `docker compose up --build` starts mosquitto and the arena; add `-f docker-compose-runner.yml` to also run
the race bot.

## ✅ Tests

```bash
python -m pytest              # unit + integration tests (the integration tests start an embedded broker)
python -m ruff check .
```

The integration tests drive the real pytactx client over MQTT: the race bot finishes a race with rank 1 and the
combat bot kills an opponent.

## 🗂️ Project layout

```
arena/                     virtual arena: engine.py (rules), server.py (MQTT), broker.py (embedded amqtt), dummies.py
config.py                  Settings (read from .env), FACTORS
docs/CONTRACTS.md          interfaces between modules (solvers, state machine, agents, arena protocol)
src/utils/algo/            TSP solvers (tsp/) and grid path finding (Dijkstra.py: A*)
src/utils/state_machine/   finite state machine used by both bots
src/utils/pytactx/         agent base classes, orientation, helpers around the pytactx client
src/bot_de_course/         race bot
src/bot_de_combat/         combat bot and its decision model (training.py)
src/images recognition/    obstacle detection from the camera
tests/unit, tests/integration
pytactx/                   upstream client library (git submodule, not modified)
```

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

# Algorithms used, problem by problem

For each exercise, the problems we ran into and the algorithm chosen to solve them. Each section says what the first
version did, and what replaced it.

## Shared building blocks

### Organising behaviours: finite state machine (State pattern)

**Problem:** a bot switches between very different behaviours (move, turn, get unstuck, flee, chase...). One large
`if/else` block grows with every idea and hides the transitions.

**Solution:** a finite state machine ([src/utils/state_machine](src/utils/state_machine)). Each behaviour is an
`AbcState` with a `handle(agent)` method and decides its own transitions with `switch_state(...)`.

The first version looked up the current state with `isinstance` over every registered state (so a subclass also
matched its parent), silently accepted unknown states, and the agent's update hook called `super(Agent)` instead of
`super()`, so no request was ever sent. The machine now:

- keeps one instance per exact state class in a dictionary (O(1) lookup), referenced by class or by enum member;
- raises `UnknownStateError` for an unregistered state and `InvalidTransitionError` when a state's `transitions`
  whitelist forbids the target;
- runs `on_exit` / `on_enter` hooks at each transition (the initial state is entered as soon as the agent is
  attached), and keeps a bounded history and the previous state;
- runs before pytactx flushes the request buffer, so the orders of the current update are sent in the same update.

### Distances: computed once, Euclidean or on the grid

Every solver receives the cities once and computes the full distance matrix with one vectorised NumPy operation
(the first version used `np.empty`, which left garbage on the diagonal). A solver can also receive a custom matrix:
the race bot passes the real walking distances on the grid (see below).

### Grid path finding: A*

**Problem:** reach a tile while walls are in the way.

**First version:** a Dijkstra loop that returned the set of explored cells instead of a path, and swapped x and y.

**Now:** `PathFinder.find_path` ([Dijkstra.py](src/utils/algo/Dijkstra.py)) runs A* with the Manhattan distance as
heuristic on the 4-connected grid. The heuristic never overestimates the remaining distance, so the path returned is a
shortest one (Dijkstra is the special case where the heuristic is 0). A binary heap with lazy deletion keeps it in
O(V log V). Cells occupied by other bots can be passed as extra walls. `distance_map` gives the BFS distance from one
cell to every reachable cell, which the race bot uses to build its distance matrix.

### Measuring the cost of a solution

The `@measure_perf` decorator ([metrics.py](src/utils/metrics.py)) logs the run time (`perf_counter`) and the peak memory
use (`tracemalloc`) of a function.

## Virtual arena ([arena](arena))

**Problem:** the jusdeliens server is gone, so nothing could be tested any more.

**Solution:** a local arena that reproduces the original MQTT protocol, so the unmodified pytactx client plays on it:

- `engine.py` is the game itself, pure Python and deterministic for a given seed: one tile per tick, a tick spent
  turning when the move changes direction, collisions, straight-line fire stopped by walls, kills, respawn, race
  checkpoints. Random walls are generated so that every free tile stays reachable (checked with a BFS).
- `server.py` connects the engine to an MQTT broker. Requests are applied under a lock between ticks, and a tick
  thread with drift correction publishes the player and arena states. Payloads are size-limited and each player's
  request rate is capped, so one client cannot slow the game down.
- `broker.py` runs an embedded amqtt broker bound to localhost, so one command is enough to play.
- `dummies.py` adds server-side opponents. They react two ticks after an enemy lines up, like a networked client:
  with no delay they always fired first and no remote bot could win a face-off.
- Players are invulnerable for a few seconds after spawning (until they fire), because the pytactx client needs
  about 3 s to connect and was shot before it could act.

## Race bot ([src/bot_de_course](src/bot_de_course))

The map (30×30 by default) holds walls and a number of checkpoints (10 by default). The bot spawns on START, must
check every checkpoint and enter START again to finish. See also [reflections.md](src/bot_de_course/reflections.md).

### 1. In which order should the checkpoints be visited? (Travelling Salesman Problem)

Visiting every checkpoint once with the shortest total distance is the Travelling Salesman Problem (TSP). All solvers
share the `ISolver` interface ([ISolver.py](src/utils/algo/ISolver.py)) and return the same result, so the bot
switches solver with `race.py --solver`.

| Solver | Algorithm | Exact | Practical size |
|---|---|---|---|
| `HeldKarpSolver` ([held_karp.py](src/utils/algo/tsp/held_karp.py)) | Dynamic programming over subsets: best path ending at city *j* after visiting subset *S*. O(n²·2ⁿ) time, vectorised with NumPy | Yes | up to ~20 cities (16 in ~0.1 s) |
| `BranchAndBoundSolver` ([optimized_bruteforce.py](src/utils/algo/tsp/optimized_bruteforce.py)) | Depth-first search that cuts any branch whose length plus a minimum spanning tree of the remaining cities (a lower bound) exceeds the best tour found; starts from a nearest-neighbour + 2-opt tour | Yes | up to ~25 cities, depends on the instance |
| `BruteForceSolver` ([bruteforce.py](src/utils/algo/tsp/bruteforce.py)) | Every order of the cities after the start ((n−1)!), half of them for closed tours since a tour and its reverse have the same length | Yes | up to 11 cities; the reference used by the tests |
| `HamiltonianSolver` ([tsp_hamilton.py](src/utils/algo/tsp/tsp_hamilton.py)) | Nearest neighbour, then 2-opt (reverse a segment) and Or-opt (move a segment of 1–3 cities) until no move improves the tour; each move is evaluated in O(1) | No (local optimum) | hundreds of cities (200 in ~0.2 s) |
| `ChristofidesSolver` ([Graph_resolver.py](src/utils/algo/tsp/Graph_resolver.py)) | Christofides (networkx): at most 1.5 × the optimum | No (guaranteed bound) | hundreds of cities |

`solve_tsp` ([tsp/\_\_init\_\_.py](src/utils/algo/tsp/__init__.py)) picks the exact Held–Karp solver up to 13
checkpoints and the 2-opt/Or-opt heuristic beyond. On random 8-city instances the heuristic is within 5 % of the
optimum, and usually equal to it.

First versions: the brute force enumerated all n! orders and discarded those not starting at the start city; the
"optimized" solver crashed (it passed a node dictionary as a networkx source); the all-pairs Dijkstra solver gave the
distance from the start to each city, not a tour; the nearest-neighbour solver had no improvement step.

### 2. Euclidean distance is not the distance the bot walks

**Problem:** the bot moves on a 4-connected grid with walls, so the straight-line distance underestimates the real
one, and the "shortest" Euclidean tour can be far from the fastest one.

**Solution:** one BFS per checkpoint gives the real walking distance between every pair of checkpoints. The solver
works on that matrix, so the tour is optimal for the moves the bot can actually make. An unreachable checkpoint
raises `UnreachableCheckpointError` instead of looping forever.

### 3. Moving between two checkpoints

Among the shortest A* paths, the bot takes one with the fewest turns, and sends one `moveTowards` per straight leg.
Turning is free when it is sent with the move (a `dir` request does not use a tick), while letting the arena turn
costs a tick per corner. On a 20×20 map with 20 % walls and 8 checkpoints, the race takes 68 ticks, exactly the
length of the optimal tour; without the combined turn it takes 87.

### 4. Knowing when a checkpoint is reached, and when to stop

The first version compared positions and `lastChecked`, which failed on START and never stopped. The bot now reads the
arena's `checked` list (checkpoints crossed on the way are skipped) and stops when it gets a rank. A wall met by
surprise (`nCollision` increases) is remembered and the path is planned again; so is a path that makes no progress for
a few updates. If the bot stands on START and must check it, the `UNSTUCK` state steps aside and comes back.

## Combat bot ([src/bot_de_combat](src/bot_de_combat))

### 1. How dangerous is each enemy? Fear factor

**Problem:** the bot sees several enemies at once and must decide whom to chase and whom to avoid.

**Solution:** a score in [0, 1] (`fear_factor` in [training.py](src/bot_de_combat/training.py)):

```
fear       = enemy_power × exposure × resilience
enemy_power = 0.5 × enemy_life/100 + 0.5 × enemy_ammo/100
exposure    = 0.3 + 0.4 × exp(−distance / 6) + 0.3 × line_of_fire
resilience  = 1 − 0.5 × (0.5 × my_life/100 + 0.5 × my_ammo/100)
```

`line_of_fire` is 0.6 when the enemy is on our row or column within firing range and has ammo, and 1.0 if it also
faces us. The score grows with the enemy's life and ammo, falls with distance and with our own strength. The first
version grew with distance and needed a hand-tuned cap.

### 2. From a score to a decision

A rule-based decision (`heuristic_decision`), first match wins:

1. our life ≤ 30 and fear ≥ 0.15 → `FLEE`;
2. no ammo and the enemy can shoot us → `FLEE`;
3. the enemy is in our line of fire and we win the shoot-out (we need fewer shots than it does) → `ATTACK`;
4. fear ≥ 0.45, or aligned and we lose the shoot-out → `FLEE`;
5. weak enemy within 12 tiles that we would beat → `OPPORTUNITY`;
6. otherwise `IGNORE`.

**Supervised model:** `DecisionModel` ([training.py](src/bot_de_combat/training.py)) learns these decisions from
generated situations: a `StandardScaler` followed by an MLP or a linear SVM, a stratified train/test split, a small
grid search with cross-validation, and joblib persistence with a format version. With 3000 samples the MLP reaches
0.99 accuracy on held-out data. Train it with
`python -m src.bot_de_combat.training --model mlp --samples 5000 --out models/decision.joblib`; the bot uses that file
when it exists and the rules otherwise.

### 3. Behaviours ([behavior/Behavior.py](src/bot_de_combat/behavior/Behavior.py))

One central function picks the state at each update from the decisions on every visible enemy, in this order:
`FLEE` (low life or high fear), `DODGE` (an enemy that would win the shoot-out can shoot us), `PURSUIT` (`ATTACK`
targets first, then `OPPORTUNITY`), otherwise a peaceful state. `FLEE` waits for 10 calm updates before giving up,
so the bot does not switch back and forth at the edge of its view range.

| State | Algorithm |
|---|---|
| `PATROL` | Walks with A* through waypoints, or random reachable tiles. |
| `PURSUIT` | Goes with A* to the nearest tile aligned with the target, within firing range and with no wall in between; faces it and fires only when the line of fire is clear (confirmed with the `d` sensor). |
| `FLEE` | Goes to the reachable tile that minimises the danger (sum of fear factors, preferring tiles aligned with no enemy). |
| `DODGE` | Steps off the row or column of the enemy that faces us. |
| `SEARCH` | Short exploration around the last known position, then back to `PATROL`. |
| `ASSIST` | Follows a friendly bot. |

**Fire control:** a shot travels along a row or a column, stops at walls and hits the first player. The bot checks
that no wall and no friend stands between it and the target before firing. Friends are given by name
(`--friends`); the first version compared LED colours.

### 4. Seeing the danger zones: kernel density heat map

A kernel density estimate (seaborn `kdeplot`, Silverman bandwidth) of the bots' positions, weighted by their fear
factor ([plt/graphs.py](src/utils/plt/graphs.py), `graph_heat_map`), shows where the danger is concentrated. It was
used to check the fear factor by eye.

## Obstacle detection from a camera ([src/images recognition](src/images%20recognition))

**Problem:** decide, from the low-resolution feed of the robot's camera, whether there is an obstacle in front of it.

**Solution:** feature extraction followed by a classifier
([detectobstacle.py](src/images%20recognition/detectobstacle.py)):

1. For each interior pixel, the gradient magnitude of the saturation channel by central differences:
   `√((L(x+1,y) − L(x−1,y))² + (L(x,y+1) − L(x,y−1))²)`. An object in front of the camera creates edges, which give
   a strong gradient.
2. Each image is summarised by the mean and the variance of those magnitudes (vectorised with NumPy).
3. Labelled images (`0` = no obstacle, `1` = obstacle) are recorded to a CSV file, then a scaled linear SVM is
   trained and checked with a confusion matrix before classifying the live feed.

The first version overwrote the variance accumulator at every pixel instead of adding to it, so the second feature
only held the last pixel's value. This exercise still needs the jusdeliens camera server, which may no longer exist.

## Known limitations

- The 2-opt/Or-opt heuristic used beyond 13 checkpoints finds a local optimum, not always the global one.
- The combat model learns from rules, so it cannot do better than those rules: it is a faster, smoother version of
  them, not a smarter one. Learning from played games (reinforcement learning on the virtual arena) would be the
  next step.
- Against several aggressive opponents the combat bot survives by fleeing once its life is low, and can stay in a
  flee/patrol cycle until another bot engages it.
- The virtual arena reproduces the documented protocol and the behaviour the bots rely on; rules of the original
  server that were not documented (exact damage, ranges) are chosen values, all configurable.
- `src/bot_de_combat/behavior_correction` is the teacher's reference material and is kept as it was.
- The arena has no authentication: any MQTT client can send requests in another player's name, publish fake
  states, or fill the player slots. It binds to localhost by default; only expose it on a network you trust. The
  embedded amqtt broker also has no packet size limit (the mosquitto configuration caps packets at 1 MiB).
