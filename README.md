# AI TRAINING

Bots for the [pytactx](https://github.com/jusdeliens/pytactx) arena (Python Tactic Matrix, by jusdeliens), together with a local MQTT virtual arena and real-time graphical viewer now that the original server is offline.

![Virtual arena viewer](docs/arena-demo.gif)

```bash
# Launch a local combat arena with 3 dummies and open the real-time GUI viewer
python -m arena --embedded-broker --mode combat --walls 0.12 --dummies 3 --respawn --gui
```

## Components

| Component | Entry point | Main source |
|---|---|---|
| Virtual arena (MQTT `"ludx"` server + embedded broker) | `python -m arena` | [arena](arena) |
| Real-time graphical arena viewer (read-only MQTT GUI) | `python -m arena.viewer` | [arena/viewer.py](arena/viewer.py) |
| Race bot (visit every checkpoint, return to `START`) | `python race.py` | [src/bot_de_course](src/bot_de_course) |
| Combat bot (battle royale, last one standing) | `python run_pytactx_bot.py` | [src/bot_de_combat](src/bot_de_combat) |
| Combat decision model training (MLP / SVM) | `python -m src.bot_de_combat.training` | [training.py](src/bot_de_combat/training.py) |
| Obstacle detection from a camera feed | `python "src/images recognition/detectobstacle.py"` | [src/images recognition](src/images%20recognition) |

## Documentation

| Guide | Covers |
|---|---|
| [arena/README.md](arena/README.md) | Virtual arena options, `--gui`, standalone MQTT viewer, `"ludx"` protocol, game rules |
| [docs/bots/README.md](docs/bots/README.md) | `.env` configuration, `race.py` & `run_pytactx_bot.py` options, LED state colours, building new bots |
| [docs/training/README.md](docs/training/README.md) | Training MLP/SVM combat decision models, 11 input features, tuning heuristics, heat maps |
| [docs/algorithms/README.md](docs/algorithms/README.md) | Architecture diagram, TSP/A* solvers, state machine, fear factor, known limitations |
| [docs/CONTRACTS.md](docs/CONTRACTS.md) | Module interfaces, grid/direction conventions, MQTT protocol & viewer contracts |

## Quick setup

Python 3.11 or newer (with `tkinter` for the optional GUI viewer).

```bash
git clone --recurse-submodules https://github.com/Mistayan/AI-Training
cd AI-Training
git submodule update --init --recursive   # if cloned without --recurse-submodules
python -m venv .venv
.venv/Scripts/activate                    # Windows (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
pip install -e ".[dev]"                   # pytest + ruff
```

Create a `.env` file at the repository root (environment variables with the same names take precedence; see [docs/bots/README.md](docs/bots/README.md) for full details):

```dotenv
ROBOTID       = my-bot
ARENA         = arena
USERNAME      = player
PASSWORD      = secret
BROKERADDRESS = 127.0.0.1
BROKERPORT    = 1883
VERBOSITY     = 3
```

## Play locally

**Race mode:**

```bash
# Terminal 1: embedded broker + race arena + live GUI
python -m arena --embedded-broker --mode race --checkpoints 8 --walls 0.2 --seed 3 --gui

# Terminal 2: race bot
python race.py --solver auto
```

**Combat mode & squad play:**

```bash
# Terminal 1: embedded broker + combat arena with built-in dummies + live GUI
python -m arena --embedded-broker --mode combat --columns 18 --rows 14 --walls 0.12 --dummies 3 --respawn --gui

# Terminal 2: launch 3 allied bots (Squad-1..Squad-3)
python run_pytactx_bot.py --id Squad --count 3 -v
```

**Standalone viewer, model training & Docker:**

```bash
# Attach the graphical viewer to any running MQTT arena/broker
python -m arena.viewer --host 127.0.0.1 --port 1883 --arena arena

# Train the combat MLP decision model (saved to models/decision.joblib)
python -m src.bot_de_combat.training --model mlp --samples 5000 --out models/decision.joblib

# Docker Compose: mosquitto + arena (add -f docker-compose-runner.yml to also start the race bot)
docker compose up --build
```

## Tests & linting

```bash
python -m pytest              # unit + integration tests (embedded amqtt broker + real pytactx clients)
python -m ruff check .
```

## Project layout

```text
arena/                     virtual arena (engine.py, server.py, broker.py, dummies.py, viewer.py)
config.py                  Settings loaded from .env / environment, FACTORS
docs/
  arena-demo.gif           live capture of the MQTT viewer (combat & race)
  CONTRACTS.md             module contracts and MQTT protocol specification
  bots/README.md           bot configuration, CLI options, LED legend & extending bots
  training/README.md       combat decision model training & obstacle classifier guide
  algorithms/README.md     architecture, TSP/A* solvers, state machine, limitations
src/
  bot_de_course/           race bot (SmartRunner, RunnerAgent, state_machine_config.py)
  bot_de_combat/           combat bot (Guard.py, behavior/Behavior.py, training.py)
  images recognition/      camera obstacle detection (detectobstacle.py)
  utils/                   TSP solvers & A* (algo/), FSM (state_machine/), agent wrappers (pytactx/)
tests/
  unit/                    fast pure unit tests
  integration/             MQTT end-to-end tests with embedded broker
pytactx/                   upstream client library (git submodule, unmodified)
```

> **Security note:** The local virtual arena has no authentication and binds to `127.0.0.1` by default; only expose it on a trusted network. See [arena/README.md](arena/README.md) and [docs/algorithms/README.md](docs/algorithms/README.md) for protocol limits and caveats.
