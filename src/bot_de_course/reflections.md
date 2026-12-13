# Runner Bot

The goal for this bot is to race against others: visit every checkpoint of the arena, then go back to START.

The map, of variable size (default 30*30), contains walls and a number of checkpoints (default 10).
Every bot spawns on START. Spawning on START does not check it: the bot checks it by entering it last,
which finishes the race (`rank > 0`).

How it works:

1. **Route** (`plan_route`): the distance between two checkpoints is the length of the shortest path on the
   4-connected grid (one BFS per checkpoint, `grid_distance_matrix`), Euclidean only when the map is unknown.
   `solve_tsp(..., start_index=START, back_to_start=True, matrix=...)` then gives the shortest closed tour
   (exact Held–Karp up to 13 checkpoints). An unreachable checkpoint raises `UnreachableCheckpointError`.
2. **Movement** (`Navigator`): among the shortest paths to the next checkpoint, take one with the fewest turns,
   and send `moveTowards` to the end of its first straight leg. The arena moves one tile per tick along a
   straight line, and a `dir` request turns without using a tick, so the turn is sent with the move
   (`TurnMode.COMBINED`): a race takes exactly the length of the tour, in ticks.
3. **Arrival**: from the arena's `checked` list and `rank`, never from the position. Checkpoints crossed on
   the way are skipped. Walls met by surprise (`nCollision` increases) are learnt and the path is planned
   again; so is a path that makes no progress for a few updates (lost requests).

Measured on a 20×20 map with 20 % walls and 8 checkpoints (unit test `test_turn_modes_ticks`), ticks to finish:
optimum 68; `COMBINED` 68, `NONE` (let the arena turn) 87, `SEPARATE` (turn, then move) 87.

# Class Diagram

```mermaid
classDiagram
    Agent <|-- BaseAgent
    BaseAgent <|-- StateAgent
    StateAgent <|-- TargetAgent
    TargetAgent <|-- RunnerAgent
    RunnerAgent <|-- SmartRunner
    RunnerAgent --* RaceRoute
    RunnerAgent --* Navigator
    SmartRunner ..> ISolver : plan_route()
    StateAgent --o StateMachine
    StateMachine --* AbcState
    AbcState <|-- OrientateState
    AbcState <|-- DeliverState
    AbcState <|-- UnstuckState
    AbcState <|-- FinishedState
    OrientateState ..> RunnerContext
    DeliverState ..> RunnerContext
    UnstuckState ..> RunnerContext
    RunnerAgent ..|> RunnerContext
    Navigator --> PathFinder

    class Agent{
        <<pytactx>>
        int x
        int y
        int dir
        list checked
        int rank
        int nCollision
        +moveTowards(x, y)
        +lookAt(dir)
        +update()
    }
    class BaseAgent{
        +go(max_updates)
        +stop()
    }
    class RunnerAgent{
        TurnMode turn_mode
        +route RaceRoute
        +next_action City
        +init_path()
    }
    class SmartRunner{
        +init_path(solver)
    }
    class RaceRoute{
        tuple cities
        float distance
        +next_target(checked, rank) City
    }
    class Navigator{
        Leg leg
        +plan(start, goal, facing) list
        +first_leg(path) Leg
        +block(cell)
        +sync(grid)
    }
    class RunnerContext{
        <<Protocol>>
    }
    class ISolver{
        +solve(start_index, back_to_start) TSPResult
    }
```
