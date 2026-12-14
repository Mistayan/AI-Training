# Configuring, Running & Extending Bots

Both bots connect over MQTT using the unmodified `pytactx.agent.Agent` client and read their configuration non-interactively via [`config.Settings`](../../config.py).

---

## 1. Connection settings (`.env` & environment variables)

Create a `.env` file at the repository root (or pass `--env PATH` to switch between profiles). Process environment variables override `.env`, and CLI flags override both. Nothing ever prompts interactively: missing required keys raise `ConfigError` listing what is missing.

```dotenv
# Player name (1 to 32 characters)
ROBOTID       = my-bot
# Arena name (must match --arena on the virtual arena)
ARENA         = arena
# Broker credentials (the local virtual arena accepts any value)
USERNAME      = player
PASSWORD      = secret
# MQTT broker host and port
BROKERADDRESS = 127.0.0.1
BROKERPORT    = 1883
# Log verbosity from 0 (quiet) to 4 (debug)
VERBOSITY     = 3
```

| Key | Required | Default | Notes |
|---|---|---|---|
| `ROBOTID` | Yes | — | 1–32 chars; overridden by `--id` |
| `ARENA` | Yes | — | Must match the running arena name |
| `USERNAME` | Yes | — | Accepted as-is by the local virtual arena |
| `PASSWORD` | Yes | — | Accepted as-is by the local virtual arena |
| `BROKERADDRESS` | Yes | — | `127.0.0.1` for a local arena |
| `BROKERPORT` | No | `1883` | Integer in `1..65535` |
| `VERBOSITY` | No | `3` | Integer in `0..4` |

> **Tip:** Two bots connecting with the same `ROBOTID` disconnect each other on the broker. Give every concurrent bot its own `--id` (or use `run_pytactx_bot.py --count N`).

---

## 2. Race bot ([race.py](../../race.py))

Visits every checkpoint once and returns to `START` as fast as possible using grid-walk BFS distances, a TSP solver (`ISolver`), and A* leg paths.

### CLI options

| Flag | Default | Values / Notes |
|---|---|---|
| `--solver` | `auto` | `auto`, `held-karp`, `branch-and-bound`, `bruteforce`, `hamiltonian`, `christofides`. `auto` picks exact `HeldKarpSolver` up to 13 checkpoints and `HamiltonianSolver` (NN + 2-opt/Or-opt) beyond. |
| `--turn-mode` | `combined` | `none`, `separate`, `combined`. `combined` sends `dir` alongside `moveTowards` so turns do not cost extra ticks. |
| `--id` | `ROBOTID` | Overrides the player name from settings. |
| `--env` | `.env` | Path to an alternate `.env` settings file. |

### Examples

```bash
# 1) Start a local race arena (with the live GUI viewer attached)
python -m arena --embedded-broker --mode race --checkpoints 8 --walls 0.2 --seed 3 --gui

# 2) Run the race bot with automatic solver selection
python race.py --solver auto --id Runner-1

# 3) Run the full race stack in Docker (mosquitto + race arena + runner)
docker compose -f docker-compose.yml -f docker-compose-runner.yml up --build
```

See [src/bot_de_course/smart_runner.py](../../src/bot_de_course/smart_runner.py) and [src/bot_de_course/state_machine_config.py](../../src/bot_de_course/state_machine_config.py) for implementation details.

---

## 3. Combat bot ([run_pytactx_bot.py](../../run_pytactx_bot.py))

Battle-royale agent (`FighterAgent`) powered by an explicit state machine ([Behavior.py](../../src/bot_de_combat/behavior/Behavior.py)) and a tactical decision model (`models/decision.joblib` when present, falling back to `heuristic_decision`).

### CLI options

| Flag | Default | Description |
|---|---|---|
| `--id` | `ROBOTID` | Player name; with `--count > 1`, prefix for `ID-1..ID-N`. |
| `--count` | `1` | Launch `N` allied bots in subprocesses (`ID-1..ID-N`, automatically registered as friends). |
| `--friends` | `[]` | Space-separated player names never to shoot (friendly fire is avoided even when aligned). |
| `--assist` | `None` | Name of a friend to follow (`ASSIST` state); automatically added to `--friends`. |
| `--patrol` | `[]` | Patrol waypoints as `X,Y` pairs (defaults to random reachable tiles). |
| `--model` | `models/decision.joblib` | Path to a trained `DecisionModel` file; falls back to `heuristic_decision` if missing. |
| `--env` | `.env` | Path to an alternate `.env` settings file. |
| `--seed` | `None` | Seed for random patrol waypoint generation (incremented per child when `--count > 1`). |
| `--max-updates` | `None` | Stop cleanly after `N` server updates. |
| `-v`, `-vv` | `0` | Logging level (`-v`: INFO, `-vv`: DEBUG). |

### Examples

```bash
# 1) Start a local combat arena with 3 built-in dummies and the live GUI
python -m arena --embedded-broker --mode combat --columns 18 --rows 14 --walls 0.12 --dummies 3 --respawn --gui

# 2) Run a single combat bot
python run_pytactx_bot.py --id Guard --patrol 3,3 14,10 -v

# 3) Launch a 3-bot allied squad (they recognise each other by name, never shoot friends)
python run_pytactx_bot.py --id Squad --count 3 --seed 7 -v

# 4) Launch a support bot following Squad-1 and using a custom trained model
python run_pytactx_bot.py --id Medic --assist Squad-1 --model models/svm.joblib
```

### LED state colours in the arena viewer

`FighterAgent` sets its LED colour on state entry (`Behavior.py`), so you can read each bot's current FSM state live in `arena.viewer`:

| State | RGB | Meaning |
|---|---|---|
| `PATROL` | `(42, 212, 117)` | Emerald green — walking patrol waypoints with A* |
| `PURSUIT` | `(0, 0, 255)` | Blue — aligning within firing range and shooting |
| `FLEE` | `(117, 117, 117)` | Grey — escaping to the safest reachable tile |
| `DODGE` | `(255, 140, 0)` | Orange — stepping off an enemy's line of fire |
| `SEARCH` | `(122, 42, 117)` | Purple — checking around the last seen enemy position |
| `ASSIST` | `(0, 255, 0)` | Bright green — following `--assist` teammate |

Server-driven `DummyBot`s and `SmartRunner` keep the default white LED `(255, 255, 255)` with a deterministic per-ID accent ring in the viewer.

---

## 4. Writing or extending your own bot

The agent hierarchy in [src/utils/pytactx/generic_agents.py](../../src/utils/pytactx/generic_agents.py) wraps `pytactx.agent.Agent` so bots stay testable and follow [docs/CONTRACTS.md](../CONTRACTS.md):

1. Subclass `StateAgent` (or `TargetAgent` for checkpoint/goal-based tasks).
2. Implement each behaviour as an `AbcState` subclass ([states.py](../../src/utils/state_machine/states.py)) with optional `transitions` whitelists, `on_enter(agent)`, `on_exit(agent)`, and `handle(agent)`.
3. Build the state machine with `EasyStateMachine(initial_state, states)` ([state_machine.py](../../src/utils/state_machine/state_machine.py)) and attach it via `agent.set_state_machine(sm)`.
4. Run the loop with `agent.go()` — `StateAgent._onUpdated` executes `sm.handle()` *before* `pytactx` flushes the request buffer, so every decision is sent in the same tick.

**Important contract rules:**
- Never import `pytactx.env` (it prompts interactively on import). Use [`config.Settings.from_env()`](../../config.py).
- Never modify `pytactx/` (it is an upstream git submodule).
- To train or replace the combat bot's `DecisionModel`, see [docs/training/README.md](../training/README.md).
