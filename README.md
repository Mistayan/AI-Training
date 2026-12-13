# AI TRAINING

Training with psycopg2 and pytactx

The repository holds three exercises built on top of pytactx:

| Exercise | Entry point | Main source |
|---|---|---|
| Race bot (visit every checkpoint as fast as possible) | [race.py](race.py) | [src/bot_de_course](src/bot_de_course) |
| Combat bot (battle royale, last one standing) | [run_pytactx_bot.py](run_pytactx_bot.py) | [src/bot_de_combat](src/bot_de_combat) |
| Obstacle detection from a camera feed | [detectobstacle.py](src/images%20recognition/detectobstacle.py) | [src/images recognition](src/images%20recognition) |

See [Algorithms used, problem by problem](#algorithms-used-problem-by-problem) for the issues met in each exercise and the algorithm chosen to solve them.

## Pytactx :

    Is a library developpeded by jusdeliens.
    -> allows us to capture images from a tiny bot.
    -> we need to annalyse the image to calculate Next Move.
    -> control this bot accordingly to the images received.

    Python Tactic Matrix abreviation. Developped by jusdeliens.
    This lib allows us to connect to a remote Bot Arena.
    The goal with this one is to elaborate a Bot with pre-defined behaviours, in order to be the last one standing.

## ⚙️ Setup

1. Clone this repo
2. Update all submodules recursively : `git submodule update --init --recursive`
```
git submodule update --init --recursive
```

3. `python -m venv venv` pour initier un environnement virtuel, pour les dépendences

4. pip install all deps in [the requirement list](requirements.txt)
```
pip install --no-cache-dir -r requirements.txt
```
5. Add a .env file in the root project directory, containing the following credentials. If you don't have any credentials, feel free [to contact us](https://jusdeliens.com/contact) to join the adventure 🚀
```.env
# The name of your player or your robot ID as str
ROBOTID         = ...
# The name of the arena to join as str
ARENA           = ...
# The broker user name provided by a Jusdeliens administrator as str
USERNAME        = ...
# The broker user password as str
PASSWORD        = ...
# The broker ip address or dns as str
BROKERADDRESS   = ...
# The broker port as int 
BROKERPORT      = ...
# Verbosity level as int from 0:no log, to 4: full debug logs
VERBOSITY       = ... 
```


## Goals of the exercice:

We aim to fight in a battle royal arena.
The goal is to be the last one standing. Therefore, we must implement different behaviors (States) in order to survive

#### mermaid/OOP reminders

```mermaid
classDiagram
    class IState
    IState : *handle()

    class State
    State o-- StateMachine
    IState <|-- State
    State : -StateMachine context
    State : +setContext(context)
    State : +switch_state(state)

    class BaseState
    State <|-- BaseState
    State : #agent
    State : -color
    State : +handle()
    State : *onHandle()



    class DecisionState
    BaseState <|-- DecisionState
    DecisionState --o  smart_eval
    DecisionState --o  networkx
    DecisionState --o  AI_algo
    DecisionState : +onHandle()
    DecisionState : -map_graph
    
    class FleeState 
    BaseState <|-- FleeState
    FleeState : +onHandle()

    class Agent
    Agent : +x
    Agent : +y
    Agent : +distance
    Agent : +orientation
    Agent : +tirer(trigger)
    Agent : +changerCouleur(r ,g ,b)
    Agent : +actualiser()
    Agent : +deplacer(x, y)
    Agent : +orienter(direction)
    Agent : *quandActualiser()
    Agent *-- StateMachineAgent

    class FollowState
    BaseState <|-- FollowState
    FollowState : -xEnemy
    FollowState : -yEnemy
    FollowState : +onHandle()

    class StateMachine
    StateMachine --|> StateMachineAgent
    StateMachine *-- State
    StateMachine : -actualState
    StateMachine : -states
    StateMachine : +add_state(state)
    StateMachine : +set_actual_state(state)
    StateMachine : +handle()
    
    
    class BotSerializer
    StateMachineAgent --o BotSerializer
    BotSerializer: +bots_list

    class StateMachineAgent
    StateMachineAgent : +quandActualiser()
    
    class GameSerializer
    StateMachineAgent --o GameSerializer
    GameSerializer: +game_dict
        
    class Bot
    BotSerializer --o Bot
    Bot: name
    Bot: x
    Bot: y
    Bot: fear_factor

```

# Embranchement des classes de manière temporelle

```mermaid
sequenceDiagram
    main->>StateMachineAgent: init
    StateMachineAgent->>user: password
    user->>StateMachineAgent: password
    StateMachineAgent ->> Agent: init
    Agent-->>StateMachineAgent: connection
    StateMachineAgent-->>Agent: onUpdate(actual_state.handle)
    StateMachineAgent-->>StateMachine: init, save ref
    StateMachineAgent->>GameSerializer: game as object ?
    GameSerializer->>StateMachineAgent: game as object
    StateMachineAgent->>StateMachine: handle("firstState")
    StateMachine->>DecisionState: handle
    DecisionState->>BotSerializer: Serialize voisins
    DecisionState->>smart_eval: evaluate fear_factor
    DecisionState->>networkx: draw map from infos
    DecisionState->>StateMachineAgent: next_state
```

# When we are required to decide on next move (State switch)

We first draw a heat-map depending on each enemy location and his score.
the plot color depends on player's score
the red area represents a danger zone. Avoid as much as possible

![img.png](assests/img.png)

If we are in a red area and a non-red area is possible to flee to, flee
If we are required to flee, we aim to escape the red area


# Algorithms used, problem by problem

This section lists, for each exercise, the problems we ran into and the algorithm used to solve each one.
Shared building blocks live in [src/utils](src/utils).

## Shared building blocks

### Organising behaviours: finite state machine (State pattern)

**Problem:** a bot must switch between very different behaviours (move, turn, get unstuck, flee, chase...) without one
large `if/else` block that grows with every new idea.

**Solution:** a finite state machine, in [src/utils/state_machine](src/utils/state_machine).
Each behaviour is an `AbcState` subclass with a single `handle(agent)` method. A state decides its own transitions by
calling `switch_state(...)`. `EasyStateMachine` builds the whole machine from an enum of states and an initial state, and
the agent calls `handle()` on every server update. `MemoryState` adds a "wait for the next refresh" flag, so a state
does not send the same order twice before the server has answered.

### Distances between entities: Euclidean distance, computed once

**Problem:** every solver needs the distance between every pair of cities or bots, and computing it inside the solver
loops wasted most of the run time.

**Solution:** the Euclidean distance (`numpy.linalg.norm`) is computed once for each unordered pair, which is
n(n-1)/2 values, in [mapping/arrays.py](src/utils/mapping/arrays.py) (`get_city_pairs_distances`, `distances`).
The result is either stored as a symmetric NumPy matrix or used as edge weights of a complete
[networkx](https://networkx.org/) graph (`entities_to_graph` in [mapping/graphs.py](src/utils/mapping/graphs.py)).
Each solver can then reuse the distances instead of recomputing them.

### Measuring the cost of a solution

The `@measure_perf` decorator ([metrics.py](src/utils/metrics.py)) logs the run time (`perf_counter`) and the peak memory
use (`tracemalloc`) of a function. We used it to compare the solvers below.

## Race bot ([src/bot_de_course](src/bot_de_course))

The map (30×30 by default) holds a random number of checkpoints ("cities", 10 by default). The bot spawns near one of
them and must visit them all. See also [reflections.md](src/bot_de_course/reflections.md).

### 1. In which order should the checkpoints be visited? (Travelling Salesman Problem)

Visiting every checkpoint once with the shortest total distance is the Travelling Salesman Problem (TSP). We tried
several approaches, all behind the common `ISolver` interface ([ISolver.py](src/utils/algo/ISolver.py)), so the bot can
switch solver with a single argument.

| Solver | Algorithm | Complexity | Result |
|---|---|---|---|
| `TSP` ([bruteforce.py](src/utils/algo/tsp/bruteforce.py)) | Exhaustive search: tries every permutation that starts at the start city, with a cache of edge distances already read | O(n!) | Always optimal, but unusable beyond about 10–11 checkpoints |
| `HamiltonianSolver` ([tsp_hamilton.py](src/utils/algo/tsp/tsp_hamilton.py)) | Greedy nearest-neighbour heuristic: from the current city, always go to the closest unvisited one, then optionally return to the start | O(n²) | Instant even for hundreds of cities, and usually close to optimal. **This is the solver used by [race.py](race.py).** |
| `MyGraph` ([Graph_resolver.py](src/utils/algo/tsp/Graph_resolver.py)) | networkx all-pairs Dijkstra | O(n³) on a complete graph | Dead end: Dijkstra gives the shortest distance from the start to each city, not a tour that visits them all |
| `TSPMap` ([optimized_bruteforce.py](src/utils/algo/tsp/optimized_bruteforce.py)) | Graph-based shortest path, as an attempt to prune the brute force | – | Work in progress, not usable yet |

Because the bot only moves on a grid, we accepted the small loss of the greedy heuristic in exchange for an answer
in milliseconds.

### 2. Can a model learn the TSP instead? (SVM experiment)

**Idea:** generate random maps, solve them with the brute-force solver, save the coordinates and optimal paths
([csv/paths.csv](csv/paths.csv)), and train a classifier to predict the visiting order
([classifiers/svm_tests.py](src/utils/classifiers/svm_tests.py)): a `StandardScaler` followed by a linear SVM.

**Result:** abandoned. A classifier predicts one label per point, while a tour is a permutation of all points, so it
cannot capture the order. The experiment did produce a reusable data generator and
plotting helpers ([plt](src/utils/plt)).

### 3. The bot loses time by moving while facing the wrong way

**Solution:** an `ORIENTATE` state that turns the bot towards its target before moving
([state_machine_config.py](src/bot_de_course/state_machine_config.py)). The direction comes from
`atan2(dy, dx)`, shifted by 90° because the grid origin is at the top-left corner, then split into four 90° sectors
(`Orientation.from_angle` in [orientation.py](src/utils/pytactx/orientation.py)).

### 4. The bot gets stuck when it spawns on the START checkpoint

**Problem:** when the bot spawns on START, the server does not count the checkpoint, and moving "to" the tile it already
stands on does nothing.

**Solution:** an `UNSTUCK` state. When the bot is at START and no checkpoint has been counted yet, it steps one tile
forward in the direction it faces, then goes back to `ORIENTATE`. The step back onto START is then counted.

### 5. The path can change during the run

The bot keeps a list of visited checkpoints. When a new path is computed (`SmartRunner.init_path`), the solver receives
that list so it skips those checkpoints, and the iterator over the path is reset.

The resulting state machine is `ORIENTATE → DELIVER → (arrived) → ORIENTATE ...`, with `DELIVER → UNSTUCK → ORIENTATE`
when the bot is stuck on START.

## Combat bot ([src/bot_de_combat](src/bot_de_combat))

### 1. How dangerous is each enemy? Fear-factor heuristic

**Problem:** the bot sees many enemies at once and must decide who to chase and who to avoid.

**Solution:** a weighted score between 0 and 1 for each enemy (`eval_fear_factor` in
[evaluate_others.py](src/utils/pytactx/evaluate_others.py)):

```
dist_factor = DIST_PENALTY × distance / MAP_MAX_DISTANCE
life_factor = LIFE_PENALTY × life / 100
ammo_factor = AMMO_PENALTY × ammo / 100
fear_factor = min(1, dist_factor × 2 × (life_factor + ammo_factor))
```

An enemy with plenty of life and ammunition is more dangerous. Distance raises the score as well, because the path to a
far target crosses other risks. The weights live in `FACTORS` in [config.py](config.py) and were tuned by hand from
observed games. An earlier version (`smart_eval` in
[behavior_correction/eval.py](src/bot_de_combat/behavior_correction/eval.py)) used an inverse distance and needed a magic
normalisation constant, which is why it was replaced.

### 2. From a score to a decision: supervised classification (SVM and MLP)

**Problem:** fixed thresholds on the fear factor were brittle, and we wanted a model that generalises from examples.

**Solution:**
1. Generate a synthetic battlefield of random bots with random life and ammo
   (`generate_data_fear_factor` in [generation.py](src/utils/generation.py)).
2. Label each bot with expert rules on distance, life, ammo, fear factor and alignment with us:
   `FLEE`, `EGGS-Terminate` (easy kill), `Potential` or `NOPE` (`extract_graph_features` in
   [mapping/graphs.py](src/utils/mapping/graphs.py)).
3. Train on the features `[distance, ammo, life]`:
   - a linear SVM ([tests/fighters/svm_fear_factor.py](tests/fighters/svm_fear_factor.py)), evaluated with a confusion
     matrix and a classification report;
   - a multi-layer perceptron with hidden layers (10, 10, 4) after a `StandardScaler`
     ([tests/fighters/MLP_fear_factor.py](tests/fighters/MLP_fear_factor.py)).
4. Check the models on a freshly generated map. We do not aim for 100 % agreement, since that would only copy the
   hand-written rules, including their mistakes.

### 3. Seeing the danger zones: kernel density heat map

**Problem:** we needed to see where the danger is concentrated, to check the fear factor and to choose where to flee.

**Solution:** a kernel density estimate (seaborn `kdeplot`, Silverman bandwidth) of the bots' positions, weighted by
their fear factor ([plt/graphs.py](src/utils/plt/graphs.py), `graph_heat_map`). Bigger markers mean easier targets, and
our bot is drawn in red. The rule that follows: if we stand in a red zone and a safer zone is reachable, flee towards it.

### 4. Behaviours ([behavior/Behavior.py](src/bot_de_combat/behavior/Behavior.py))

Each behaviour is a state that picks the next one itself. The bot's LED colour shows the current state.

| Behaviour | Algorithm |
|---|---|
| `Patrol` | Loops over a list of waypoints. Switches to `Pursuit` as soon as an enemy is within firing range. |
| `Pursuit` | Turns towards the nearest enemy (minimum Euclidean distance) and moves closer until it is aligned to fire. Switches to `Flee` when life ≤ 20 and back to `Patrol` when no enemy is near. |
| `Flee` | Turns to the opposite direction plus a random ±90° (so the bot is harder to predict) and moves 2 tiles, until no enemy is in range. |
| `Dodge` | Moves away from the nearest enemy along the main axis, then takes a random side step. |
| `Search` | Short random walk while turning, limited to a few rounds before going back to the previous behaviour. |
| `Assist` | Follows a friendly bot by name. |

**Fire control:** a shot can only hit along a row or a column, so `a_portee_de_tir` checks that the target is on the
same x or y as us and within 6 tiles (or reported by the distance sensor) before calling `tirer()`.

### 5. Going around obstacles: Dijkstra on the grid

`PathFinder` ([algo/Dijkstra.py](src/utils/algo/Dijkstra.py)) runs Dijkstra's algorithm with a binary heap
(`heapq`) on a 4-connected grid, where `#` marks a wall. Every move costs 1, so in practice it explores the grid like a
breadth-first search, in O(V log V). The `Pursuit` behaviour of
[BehaviorV2.py](src/bot_de_combat/behavior/BehaviorV2.py) creates one for maps with obstacles, but does not use it to
choose its moves yet.

## Obstacle detection from a camera ([src/images recognition](src/images%20recognition))

**Problem:** decide, from the low-resolution feed of the robot's camera, whether there is an obstacle in front of it.

**Solution:** classic feature extraction followed by a classifier
([detectobstacle.py](src/images%20recognition/detectobstacle.py)):
1. For each pixel, compute the gradient magnitude of the saturation channel by central differences:
   `√((L(x+1,y) − L(x−1,y))² + (L(x,y+1) − L(x,y−1))²)`. An object in front of the camera creates edges, which give a
   strong gradient.
2. Sum it up as two features per image: the mean gradient and the variance of the gradient.
3. Record labelled images (`0` = no obstacle, `1` = obstacle) into `csv/imgs.csv`, train a linear SVM on them
   (a k-NN classifier was also tried), check it with a confusion matrix, then classify the live feed.

## Known limitations

- The greedy TSP heuristic is not optimal. A 2-opt pass on its output would be a cheap improvement.
- `TSPMap` and `MyGraph` are unfinished experiments and are not used by the bots.
- `PathFinder.solve` returns the set of explored cells rather than the path itself. The path still has to be rebuilt
  from parent links.
- The labels used to train the fear-factor classifiers come from hand-written rules, so the models cannot do better
  than those rules.
