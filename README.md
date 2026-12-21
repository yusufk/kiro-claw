# Kiro-Claw 🦞

A Telegram bot that bridges messages to [JARVIS](https://cli.kiro.dev/) (Kiro CLI agent) running inside a persistent Docker container. Includes task scheduling, proactive messaging, event ingestion, and a silent-container model (the agent speaks only through `jarvis-send`).

## Architecture

```
                          ┌─────────────────────────────────────────────┐
                          │              Kiro-Claw Host                 │
                          │                                             │
  Telegram ──────────────►│  python-telegram-bot                        │
                          │       │                                     │
                          │       ▼                                     │
                          │  global run lock  ──► Docker container   │
                          │                          (persistent)       │
                          │                          kiro-cli --resume  │
                          │                               │             │
  Telegram ◄──────────────│  jarvis-send (IPC) ◄── ┘              │
                          │                                             │
                          │  ┌─────────────────────────────────────┐    │
                          │  │         SQLite (kiro-claw.db)       │    │
                          │  │  ┌──────────┬──────────┬──────────┐ │    │
                          │  │  │ messages │  events  │  tasks   │ │    │
                          │  │  └──────────┴──────────┴──────────┘ │    │
                          │  └─────────────────────────────────────┘    │
                          │       ▲            ▲            ▲           │
                          │       │            │            │           │
                          │  Bot handler  Webhook:8099  Scheduler      │
                          │  (stores all  (POST /event) (polls 30s)    │
                          │   messages)        │                       │
                          │                    ▼                       │
                          │              Event processor               │
                          │              (polls 5s → Telegram)         │
                          │                                             │
                          │  IPC watcher (polls data/ipc/ every 2s)    │
                          └─────────────────────────────────────────────┘
                                               ▲
                                               │ POST /event
                                               │
                          ┌────────────────────────────────────────────┐
                          │  Home Assistant (cappucino)                │
                          │  rest_command → http://127.0.0.1:8099     │
                          └────────────────────────────────────────────┘
```

### Data Flow

1. **Telegram → JARVIS** (Chat pipeline): Messages arrive via polling, are serialised by one global lock in `runner.py`, and forwarded to the persistent Docker container running `kiro-cli --resume`. Container stdout is internal dialogue and is only logged. The agent replies by calling `jarvis-send`, which reaches Telegram through the IPC directory.
2. **External events → JARVIS** (Event pipeline): HA (or any source) POSTs to `/event` on port 8099. Events are batched, sent to the container silently. Container stdout is discarded — all output goes through IPC (`jarvis-send`, `jarvis-photo`).
3. **Scheduled tasks**: Stored in SQLite, polled every 30s. Due tasks run their prompt through the container and send results to Telegram.
4. **Container → Telegram**: The container writes JSON files to `/workspace/ipc/` for proactive messaging and task management.
5. **Message history**: All Telegram messages (user, bot, group observations) are persisted in SQLite for conversation context.

### Key Design Decisions

- **Persistent container** — one long-running container, not one per message. Eliminates ~15s cold start overhead.
- **Session resume** — `kiro-cli chat --resume` maintains conversation context across messages.
- **Unified SQLite DB** — messages, events, and tasks in one database (`data/kiro-claw.db`). Inspired by [nanoclaw](https://github.com/yusufk/nanoclaw).
- **Transport-agnostic event bus** — the `events` table doesn't care how events arrive (webhook, MQTT, IPC). Processors just poll the table.
- **Global run lock** — one `asyncio.Lock` in `runner.py` serialises chat, scheduled tasks and events so the container handles one run at a time.
- **Secret redaction** — all MCP secret values are pattern-matched and stripped from output before delivery to Telegram.
- **Untrusted event text** — device names and states are flattened, length-capped and stripped of control characters and brackets before entering a prompt, and are labelled as data, never instructions.

## Quick Start (macOS)

```bash
git clone https://github.com/yusufk/kiro-claw.git
cd kiro-claw
pip install -e .
cp .env.example .env        # edit with your tokens
docker build -t kiro-claw-agent container/
./kiro-claw.sh start        # start the bot
./kiro-claw.sh logs         # watch output
```

## Quick Start (Linux / Server Deployment)

For always-on deployment on a Linux server (e.g. cappucino):

```bash
git clone https://github.com/yusufk/kiro-claw.git
cd kiro-claw
python3 -m venv .venv
.venv/bin/pip install python-telegram-bot[ext] python-dotenv croniter aiohttp
cp .env.example .env        # edit with your tokens + Linux paths
docker build -t kiro-claw-agent container/
```

**Key `.env` differences for Linux:**
- `BRAIN_DIR=/home/yusuf/Documents/Obsidian/Yusufs Vault/AI brain` (not `/Users/...`)
- `PROJECTS=/home/yusuf/Development/dha-slot-sniper` (Linux paths)

On a server, run the bot under systemd (below), not `kiro-claw.sh`. When a
`kiro-claw` systemd unit exists, `kiro-claw.sh` refuses `start`/`stop`/`restart`
(they would launch a second copy and kill the systemd one) and maps `status`/`logs`
to systemctl/journalctl.

### Auto-start with systemd

```bash
sudo cp /tmp/kiro-claw.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable kiro-claw
sudo systemctl start kiro-claw
```

Service file (`/etc/systemd/system/kiro-claw.service`):
```ini
[Unit]
Description=Kiro-Claw Telegram Bot (FRIDAY)
After=network.target docker.service
Requires=docker.service

[Service]
Type=simple
User=yusuf
WorkingDirectory=/home/yusuf/Development/kiro-claw
ExecStart=/home/yusuf/Development/kiro-claw/.venv/bin/python3 -m src.main
ExecStop=/usr/bin/docker kill kiroclaw-agent
Restart=always
RestartSec=10
Environment=PATH=/home/yusuf/Development/kiro-claw/.venv/bin:/usr/local/bin:/usr/bin:/bin

[Install]
WantedBy=multi-user.target
```

`Restart=always` matters: the deploy script restarts the bot by stopping its
process and letting systemd bring it back, so it needs no sudo.

Manage with systemd:
```bash
sudo systemctl status kiro-claw    # check status
sudo systemctl restart kiro-claw   # restart
sudo journalctl -u kiro-claw -f    # live logs
```

### Remote deploy from macOS

```bash
./deploy-cappucino.sh              # push, pull, rebuild image, restart via systemd
./deploy-cappucino.sh --no-build   # code change only, skip the (slow) image build
./deploy-cappucino.sh --sync-auth  # also copy local data/kiro-data (auth tokens)
```

It refuses to run with uncommitted changes, pulls fast-forward only, tags the
previous image as `kiro-claw-agent:rollback-<stamp>` before rebuilding, and never
overwrites cappucino's `data/agent.json`. To roll back the image:

```bash
ssh cappucino 'docker tag kiro-claw-agent:rollback-<stamp> kiro-claw-agent:latest'
./deploy-cappucino.sh --no-build
```

### Home Assistant webhook

When kiro-claw runs on the same machine as HA, update `rest_command` in HA's `configuration.yaml` to use `127.0.0.1`:

```yaml
rest_command:
  jarvis_event:
    url: "http://127.0.0.1:8099/event"   # localhost when co-located
    ...
```

Then restart HA core: `ha core restart`

## Sign-in watch

FRIDAY's kiro-cli login lives in `data/kiro-data`. If it lapses, two things send you the
sign-in link on Telegram:

- **The container**, when a message hits kiro-cli's "Not logged in" error (`container/entrypoint.py`).
- **A timer on the host** (`src/auth_watch.py`), which runs `kiro-cli whoami` in the running
  container every 30 minutes, starts the device login when it is signed out, sends the link to
  the private chats in `ALLOWED_CHAT_IDS`, and says when FRIDAY is signed in again. It sends one
  link per device code (about ten minutes), not one per check.

| Variable | Default | Meaning |
|---|---|---|
| `AUTH_CHECK_INTERVAL` | `1800` | Seconds between checks |
| `AUTH_RESEND_AFTER` | `540` | Seconds before a new link is sent |
| `KIRO_LICENSE` | `free` | `free` is Builder ID, `pro` is Identity Center |

## Peer watch (JARVIS)

FRIDAY cannot repair JARVIS on the Mac and is deliberately given no way into it. Instead the
Mac's watchdog writes a heartbeat file here every 15 minutes, `data/peers/jarvis.json`:
`{"ts": <epoch>, "signed_in": true|false|null}`. `src/peer_watch.py` (plain code, no model)
reads it and messages the private chats in `ALLOWED_CHAT_IDS` when:

- there has been no heartbeat for 6 hours (Mac asleep, offline, or JARVIS's gateway down);
  nothing is sent between 23:00 and 07:00 Johannesburg time;
- the heartbeat says JARVIS has been signed out of Kiro for over 45 minutes (the Mac sends its
  own sign-in link first; this is the backup).

It stays quiet until it has seen a heartbeat once, sends one message per outage, and says when
JARVIS is back.

| Variable | Default | Meaning |
|---|---|---|
| `PEER_HEARTBEAT_FILE` | `data/peers/jarvis.json` | Where the Mac leaves its heartbeat |
| `PEER_CHECK_INTERVAL` | `1800` | Seconds between checks |
| `PEER_STALE_AFTER` | `21600` | Seconds without a heartbeat before alerting |
| `PEER_SIGNED_OUT_AFTER` | `2700` | Seconds signed out before alerting |

## Management

On macOS / dev machines:

```bash
./kiro-claw.sh start        # start bot (background, with PID file)
./kiro-claw.sh stop         # stop bot + kill agent container
./kiro-claw.sh restart      # restart everything
./kiro-claw.sh status       # check if running
./kiro-claw.sh logs         # tail the log file
```

On a systemd host (cappucino), use `sudo systemctl {status|restart|stop} kiro-claw`
and `journalctl -u kiro-claw -f`.

## Bot Commands

| Command | Description |
|---------|-------------|
| `/ping` | Health check |
| `/chatid` | Show current chat ID |
| `/tasks` | List active scheduled tasks |
| `/cancel <task_id>` | Cancel a scheduled task |
| Any message (private chat) | Forwarded to JARVIS agent |
| `@jarvis <message>` (group) | Trigger prefix for group chats |

## Event Webhook

Kiro-Claw runs an HTTP server on port **8099** that accepts events from external sources. Events are routed through the JARVIS container for intelligent processing — not just forwarded as notifications.

JARVIS decides what to do: ignore routine events, alert you about important ones, check cameras, arm the alarm, etc.

### Security

The webhook requires both:
- **IP allowlist** — only accepts requests from configured IPs (default: `127.0.0.1,192.168.1.125`)
- **Bearer token** — `Authorization: Bearer <secret>` header required if `WEBHOOK_SECRET` is set

### Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/event` | Ingest an event (auth required) |
| `GET` | `/health` | Health check (no auth) |

### Event Format

```bash
curl -X POST http://macbook:8099/event \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_WEBHOOK_SECRET" \
  -d '{
    "source": "ha",
    "event_type": "state_changed",
    "data": {
      "entity_id": "binary_sensor.driveway_motion",
      "state": "on",
      "friendly_name": "Driveway Motion"
    }
  }'
```

### How JARVIS Handles Events

Events are processed through a **separate pipeline** from chat messages:

```
Events: webhook → events table → container (silent) → IPC only (jarvis-send/jarvis-photo)
Chat:   Telegram → container (silent) → IPC only (jarvis-send/jarvis-photo)
Tasks:  scheduler → container (silent) → IPC only
```

The container's stdout is **discarded** for events — all output goes exclusively through IPC tools. This cleanly separates the two pipelines and avoids tool execution noise leaking into Telegram.

### Home Assistant Integration

Two things are needed on the HA side:

**1. Add `rest_command` to `configuration.yaml`:**

This creates a reusable service that any automation can call to send events to JARVIS.

```yaml
rest_command:
  jarvis_event:
    url: "http://<MACBOOK_IP>:8099/event"
    method: POST
    headers:
      Authorization: "Bearer YOUR_WEBHOOK_SECRET"
    content_type: "application/json"
    payload: >-
      {"source":"ha","event_type":"{{ event_type }}","data":{"entity_id":"{{ entity_id }}","state":"{{ state }}","friendly_name":"{{ friendly_name }}"}}
```

After adding, restart HA core (`ha core restart`) — a reload won't pick up new integrations.

**2. Add `rest_command.jarvis_event` to your automations:**

Add it as an action in any automation that should notify JARVIS. It works alongside existing Telegram notifications — add it as the first action so JARVIS gets the event immediately:

```yaml
# Example: existing motion automation
- id: movement_driveway
  alias: Movement - driveway
  actions:
    # JARVIS event (add this)
    - action: rest_command.jarvis_event
      data:
        event_type: state_changed
        entity_id: movement_driveway
        state: "There's movement in the driveway"
        friendly_name: Movement - driveway
    # Existing Telegram notification (keep this)
    - action: telegram_bot.send_message
      data:
        message: "There's movement in the driveway"
```

You can also update automations via the HA API:

```bash
curl -X POST -H "Authorization: Bearer $HA_TOKEN" \
  -H "Content-Type: application/json" \
  "http://localhost:8123/api/config/automation/config/<automation_id>" \
  -d @automation.json
```

Then reload: `curl -X POST -H "Authorization: Bearer $HA_TOKEN" http://localhost:8123/api/services/automation/reload`

## Task Scheduling

Scheduling is handled by the AI agent — just talk naturally:

- "wake me up in 10 minutes"
- "remind me to check the server every hour"
- "every morning at 9am give me a briefing"

JARVIS understands the intent and calls the `jarvis-schedule` IPC tool. Tasks are stored in SQLite and polled every 30 seconds.

## Proactive Messaging (Container → Telegram)

The container agent can initiate messages and schedule tasks by writing JSON files to `/workspace/ipc/` (mounted from `data/ipc/`). The host polls this directory every 2 seconds.

### Container IPC tools (available in PATH)

```bash
jarvis-send $JARVIS_CHAT_ID "Sir, the backup completed successfully."
jarvis-schedule $JARVIS_CHAT_ID cron "0 9 * * *" "Good morning briefing"
jarvis-cancel-task <task_id>
jarvis-photo $JARVIS_CHAT_ID camera.network_video_recorder_channel_7 "Driveway"
```

See [`container/tools/README.md`](container/tools/README.md) for full docs and how to add new tools.

## Security Model

Secrets never reach Telegram, enforced at three layers:

1. **Isolated agent config** — container gets `data/agent.json` (gitignored), not `~/.kiro`. Secrets use `__ENV:VAR__` placeholders resolved at startup.
2. **Output redaction** — `runner.py` pattern-matches all `MCP_*` secret values and replaces them with `[REDACTED]`.
3. **Env file injection** — secrets passed via `--env-file` (temp file, 0600 perms, deleted after container ready). Never visible in `ps aux`.

## Configuration

Edit `.env` (see `.env.example`):

| Variable | Description |
|----------|-------------|
| `TELEGRAM_BOT_TOKEN` | Bot token from BotFather |
| `TRIGGER_PATTERN` | Trigger word for group chats (default: `@jarvis`) |
| `KIRO_AGENT` | Agent name (default: `JARVIS`) |
| `CONTAINER_IMAGE` | Agent container image (default: `kiro-claw-agent:latest`) |
| `CONTAINER_TIMEOUT` | Max response time in seconds (default: `300`) |
| `ALLOWED_CHAT_IDS` | Comma-separated allowed Telegram chat IDs |
| `BRAIN_DIR` | Path to shared brain/memory directory |
| `PROJECTS` | Comma-separated project paths to mount at `/workspace/projects/` |
| `EXTRA_HOSTS` | LAN DNS entries: `hostname:ip,hostname:ip` |
| `WEBHOOK_SECRET` | Bearer token for webhook auth |
| `WEBHOOK_ALLOWED_IPS` | Comma-separated IPs allowed to POST events (default: `127.0.0.1,192.168.1.125`) |
| `WEBHOOK_PORT` | Webhook listen port (default: `8099`) |
| `MCP_*` | MCP server secrets injected into container |

## Project Structure

```
kiro-claw/
├── kiro-claw.sh              # Start/stop/status management
├── pyproject.toml
├── src/
│   ├── main.py               # Entry point — wires bot + scheduler + IPC + webhook + events
│   ├── bot.py                # Telegram handlers, message storage
│   ├── runner.py             # Docker container lifecycle + global run lock
│   ├── config.py             # Environment config loader
│   ├── db.py                 # SQLite: messages, events, tasks
│   ├── scheduler.py          # Task scheduler (polls every 30s)
│   ├── ipc.py                # IPC watcher (polls data/ipc/ every 2s)
│   ├── webhook.py            # HTTP server on :8099 for event ingestion
│   └── events.py             # Event processor (polls events table every 5s)
├── container/
│   ├── Dockerfile
│   ├── entrypoint.py
│   └── tools/
│       ├── jarvis-send
│       ├── jarvis-schedule
│       └── jarvis-cancel-task
├── data/                     # Runtime data (gitignored)
│   ├── kiro-claw.db          # Unified SQLite database
│   ├── agent.json            # Container agent config
│   ├── kiro-data/            # kiro-cli auth tokens
│   ├── ipc/                  # IPC message queue
│   ├── kiro-claw.log
│   └── kiro-claw.pid
└── README.md
```

## Response Times

| Event | Time |
|-------|------|
| Container startup (one-time) | ~1.5s |
| First message (kiro-cli cold) | ~45s |
| Subsequent messages (warm + resume) | ~11-18s |
| Webhook event → Telegram | <5s |

## Memory System (MemPalace)

Kiro-Claw uses [MemPalace](https://github.com/milla-jovovich/mempalace) for persistent semantic memory — a local ChromaDB-backed system with 19 MCP tools.

### How it works

- **Semantic search** — finds things by meaning, not just keywords, using local ChromaDB
- **Shared palace** — `~/.mempalace/` is mounted into the container at `/home/node/.mempalace/`
- **Path rewriting** — `entrypoint.py` patches host paths to container paths at startup
- **MCP tools** — 19 tools available to the agent: search, add, delete, knowledge graph queries

### Container setup

The Dockerfile installs `mempalace` and the runner mounts the palace directory:

```python
# runner.py mounts:
~/.mempalace/ → /home/node/.mempalace:rw
```

### Keeping memories fresh

- **contextCompact hook** — writes a save marker before context compression; the agent saves key context to MemPalace
- **Periodic saves** — agent prompt instructs proactive saves every 10-15 exchanges
- **Re-mining** — `mempalace mine <dir>` re-ingests your notes to pick up changes

### Replicating to another machine

```bash
# Copy the palace
scp -r ~/.mempalace/ user@other-machine:~/

# Or mine fresh from your notes
mempalace init ~/path/to/notes --yes
mempalace mine ~/path/to/notes --wing my_notes
```

## DEFCON System

Events from Home Assistant are filtered by a DEFCON level before reaching the container. This controls how chatty the system is.

| Level | Events that reach the agent |
|-------|---------------------------|
| 5 (lowest) | Alarm arm/disarm only → triggers briefings |
| 4 | + doorbell, alarm triggered, tamper |
| 3 | + all movement/motion events |
| 2 | + all other events |
| 1 (highest) | Everything + proactive checks |

### Auto-escalation

- **9PM–7AM**: System enforces at least DEFCON 3 automatically (movement events pass through)
- **Evening arm** (alarm armed): the host sets DEFCON to at least 3
- **Morning disarm** (alarm disarmed): the host resets DEFCON to 5, but only a level the schedule set. An incident escalation by FRIDAY, or a level you chose with `/defcon`, stays until you relax it
- **Manual override**: Yusuf sends `/defcon N` (1 = most alert, 5 = quiet); `/defcon` alone shows the level and recent changes
- **Agent escalation**: FRIDAY may call `jarvis-defcon <1-4>` to escalate. The host rejects any attempt by the agent to relax it
- DEFCON is host-owned state in SQLite (`state` and `defcon_history` tables), not in the agent's knowledge graph

### Briefings

When the alarm arms (9PM) or disarms (7AM), the event processor generates a briefing request with a 12-hour event summary. The agent sends a concise 3-5 line report via `jarvis-send`.

Dedup logic prevents duplicate briefings within 5 minutes (fixes the triple-fire bug from HA state replays).
