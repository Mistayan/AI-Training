# Virtual arena

A local stand-in for the old jusdeliens "tactx" arena. It speaks the same MQTT protocol, so the
unmodified `pytactx.agent.Agent` client and the bots in this repo can play against it.
Full contract: [docs/CONTRACTS.md](../docs/CONTRACTS.md), section 5.

## Run

```bash
# everything in one process (amqtt broker embedded, localhost only)
python -m arena --embedded-broker --mode combat --dummies 2 --render 10 -v

# with an external broker (mosquitto, ...)
python -m arena --host 127.0.0.1 --port 1883 --mode race --checkpoints 5 --seed 1

# docker: mosquitto + arena (broker published on 127.0.0.1:1883)
docker compose up --build
```

`python -m arena --help` lists every option: `--mode race|combat`, `--arena NAME`, `--columns`, `--rows`,
`--checkpoints`, `--walls`, `--seed`, `--tick`, `--respawn`, `--spawn-protection TICKS`, `--dummies N`,
`--idle-timeout`, `--render [N]`, `--gui`, `--host`, `--port`, `--embedded-broker`, `--advertise ADDRESS`,
`--username`, `--password`, `-v`/`-vv`.

At startup the arena prints the bot settings to use, for example
`BROKERADDRESS=127.0.0.1 BROKERPORT=1883 ARENA=arena USERNAME=<any> PASSWORD=<any>`.
The broker accepts any username and password. See [docs/bots/README.md](../docs/bots/README.md) for bot configuration.

## Graphical viewer

![Virtual arena viewer](../docs/arena-demo.gif)

A read-only Tkinter GUI subscribes over MQTT (`ludx/server/state/{arena}` and `ludx/clients/state/{arena}/+`)
and renders beveled walls, checkerboard tiles, coordinate ticks, fading movement trails, clipped vision rings,
multi-layer laser beams with impact sparks, spawn shield halos, a status-coloured leaderboard, click-to-inspect
HUD (LED swatch, HP/ammo bars, stats), colour-coded event log, and a mode-aware legend bar:

```bash
# attach to any running arena/broker (reads .env by default, or pass --host/--port/--arena)
python -m arena.viewer

# start an embedded local arena with dummies and open the viewer at once
python -m arena --embedded-broker --mode combat --dummies 3 --gui
```

`python -m arena.viewer` options: `--host`, `--port`, `--arena`, `--username`, `--password`, `--env PATH`,
`--fps` (default `20`), `--fire-range` (default `6`), `--view-range` (default `8.0`), `--no-trails`, `-v`/`-vv`.

- Server-driven dummies publish their state on `ludx/clients/state/{arena}/{playerId}` each tick so MQTT
  spectators see them without extra configuration.
- On Windows, the viewer ignores the OS `USERNAME` environment variable unless `BROKERADDRESS` / `PASSWORD`
  are set in the environment or a `.env` file is used.
- Full contract: [docs/CONTRACTS.md](../docs/CONTRACTS.md), section 5.

## Protocol

| Topic | Direction | Payload |
|---|---|---|
| `ludx/clients/request/{arena}/{playerId}` | bot → arena | JSON object of requests |
| `ludx/server/request/{arena}` | bot → arena | arena rule requests (logged, ignored) |
| `ludx/clients/state/{arena}/{playerId}` | arena → bot | player state, every tick |
| `ludx/server/state/{arena}` | arena → all | arena state, every tick |

Requests: `x`/`y` (go to a tile), `dx`/`dy` (relative move), `dir` (0 east, 1 north, 2 west, 3 south),
`fire` (bool or point list), `weapon`, `die`, `led`, `ping`, `nExe`. Unknown keys are ignored.
A player joins with its first valid request (pytactx sends a ping on connect) and is removed after
30 s without any request (`--idle-timeout`).

## Rules (summary)

- One tick every `--tick` seconds (0.1 s by default). A player moves one tile per tick, and a tick is
  spent turning when the move changes its direction. Walls, borders and (in combat) other players
  stop the move.
- Combat: while `fire` is on, each tick uses 1 ammo and hits the first player in line within 6 tiles
  for 10 damage. A kill gives +20 life and the victim's ammo. Score = 100 × kills + 10 × hits. The last
  player alive wins, unless `--respawn` is set.
- Race: visit every checkpoint, then go back to START. Rank is the finish order, score = 1000 // rank.
- `--dummies N` adds server-driven opponents (`dummy-1`, ...): they fire when an enemy is in line and
  walk at random otherwise.

## Notes and limits

- Binds/connects to `127.0.0.1` by default. The embedded broker and the mosquitto config allow
  anonymous access, so only expose them on a trusted network.
- Payloads over 64 KiB are dropped, as is anything that is not a JSON object. Each player can send
  at most 50 requests per second; the extra ones are dropped. pytactx sends its source files once
  (`nExe`), base64-encoded, from the bot script's folder. That content is counted, never stored or
  logged. If the folder is large the message goes over 64 KiB and is dropped, along with any other
  request sent in the same message.
- pytactx uses the player id as its MQTT client id. Two bots with the same id disconnect each other.
- Tests: `python -m pytest tests/integration -m integration` (embedded broker, real pytactx agents).
