# STEMbotix AI

A browser-based educational platform for teaching coding, robotics, and hardware electronics. It combines an AI tutor, a visual block editor, a multi-language programming IDE, an ESP32 circuit simulator, and a firmware studio that compiles and flashes real Arduino/ESP32 boards — all driven by LLMs through OpenRouter.

---

## Table of Contents

- [Features](#features)
- [Architecture](#architecture)
- [Tech Stack](#tech-stack)
- [Setup](#setup)
  - [Prerequisites](#prerequisites)
  - [Local Development](#local-development)
  - [Deploying on a VPS (no Docker)](#deploying-on-a-vps-no-docker)
  - [Environment Variables](#environment-variables)
- [Project Structure](#project-structure)
- [API Reference](#api-reference)
- [Deployment](#deployment)
- [Troubleshooting](#troubleshooting)

---

## Features

### 1. AI Tutor Chat (`/`)

The main entry point. A conversational tutor for STEM questions, with optional image input.

- Text chat backed by an LLM via OpenRouter (`POST /api/chat`)
- **Vision support** — attach a photo of a circuit, a worksheet, or a breadboard and ask about it; routed to a vision-capable model
- **Voice mode** — speak a question, get a spoken answer (`POST /api/voice`):
  - Speech-to-text via `faster-whisper` (runs locally, downloads a ~150 MB model on first use)
  - Text-to-speech via `edge-tts` (Microsoft Edge voices, no API key required)
  - Multi-language: pass `lang` to pick the reply voice
  - Long answers are trimmed to ~240 characters for the spoken reply while the full text is still returned
- **Zero-latency NLP intent classifier** (`static/nlp_blockzie_intent.js`) — runs entirely client-side to detect when a teacher is asking for block code in natural language ("make an LED blink") and routes straight to the Blockzie generator instead of the chat model

### 2. Blockzie — Visual Block Programming (`/blockzie`)

A Scratch/Blockly-style block editor bundled as a standalone web app under `static/blockzie/`, driven by the backend through **Playwright** browser automation. The backend runs a headless Chromium instance pointed at the editor and injects JavaScript to manipulate the workspace.

Capabilities:

- Open, close, and control the editor remotely (`/blockzie/open`, `/blockzie/close`)
- Inject or append program text (`/blockzie/inject`, `/blockzie/append`)
- Load a workspace from XML (`/blockzie/load_xml`), export it back out (`/blockzie/export`)
- Start, stop, clear, and remove blocks by type
- **AI block generation** (`/blockzie/generate`) — natural language in, working blocks on screen

The text-to-blocks pipeline runs in three stages:

1. Natural language → LLM → intermediate pseudo-code sequence
2. Pseudo-code → `stemx_text_to_xml.py`, a large regex parsing engine → Blockzie XML
3. XML → `POST /blockzie/load_xml` → Playwright injects it into the live workspace

This split means the fragile XML generation is done by deterministic code, not the model — the model only has to produce a simple pseudo-code line sequence.

### 3. Programming Lab (`/programming-lab`)

A full IDE in the browser: CodeMirror editor, embedded terminal, and an AI assistant panel.

- **Run code** in Python, JavaScript, C, and C++ (`POST /api/lab/run`) — code is written to a temp file and executed with the local toolchain (`python`, `node`, `g++`), with stdout/stderr streamed back to the terminal
- **Interactive terminal sessions** — start a long-lived process, send input to it, kill it (`/api/lab/terminal/start`, `/send`, `/kill`)
- **Agentic generation** (`/api/lab/agentic`) — ask for a program; the backend generates it, extracts the code block by regex, and *runs it to verify the output* before handing it back
- **Streaming generation** (`/api/lab/generate/stream`) — token-by-token output for a live typing effect
- **Fix my code** (`/api/lab/fix`) — paste broken code plus its error, get a corrected version
- **Explain my code** (`/api/lab/explain`) — line-by-line explanation tuned for learners
- **Contextual chat** (`/api/lab/chat`) — chat with the current editor buffer as context

### 4. Firmware Studio (`/ide`)

Generates, compiles, and flashes real Arduino/ESP32 firmware server-side.

- **AI code generation** (`/api/firmware/ai_generate`) — the prompt carries the board family, FQBN, pin mappings, WiFi availability, requested libraries, and conversation history, so the generated sketch actually matches the hardware
- **Dry compile validation** — every generated sketch is compiled with `arduino-cli` before it's returned, and syntax errors are fed back into the generation loop
- **Serial upload** (`/api/firmware/push_code`) — compiles and flashes over USB via `arduino-cli upload`
- **OTA updates** (`/api/firmware/ota_push`) — compiles, then POSTs the binary to the device's own `/update` endpoint over WiFi
- **Device registry** (`/api/firmware/register_device`, `/api/firmware/devices`, `/api/firmware/device_ping`) — boards check in with their IP and FQBN
- Default board: `esp32:esp32:esp32`, overridable per-request or via `FIRMWARE_DEFAULT_FQBN`
- Compilation runs as an async subprocess with a 120-second timeout

The editor in `ide.html` is custom-built — a plain `<textarea>` with a line-number overlay, not CodeMirror or Monaco.

### 5. ESP32 Circuit Simulator (`/simulator`, `/esp32-simulator`)

An interactive drag-and-drop breadboard where an AI planner can build circuits for you.

- Ask for a circuit in plain English ("build a temperature sensor circuit") and `ai_planner.py` constructs a constrained prompt listing only the components and pins that actually exist
- The model returns structured JSON with X/Y component coordinates and edge connections (`from pin 4 → to DHT data`), which the frontend draws automatically
- **Supported components**: `esp32`, `led_red`, `led_green`, `led_blue`, `resistor`, `buzzer`, `servo`, `motor`, `button`, `potentiometer`, `ldr`, `ultrasonic`, `dht11`
- Pin validation is enforced per part — the planner can only wire to pins the component really has
- Two endpoints: `/api/sim_ai` (planner) and `/api/sim` (secondary simulator route)

Deeper implementation notes live in [docs/esp32-simulator-internals.md](docs/esp32-simulator-internals.md).

### 6. IoT Telemetry & Command Queue (`/iot`)

For physical STEMbotix hardware in the field.

- **Telemetry ingestion** (`POST /api/iot/telemetry`) — devices push readings (temperature, humidity, etc.)
- **Latest reading** (`GET /api/iot/device/{device_id}/latest`)
- **Command queue** (`POST /api/iot/device/{device_id}/command`) — queue a command from the dashboard
- **Command polling** (`GET /api/iot/device/{device_id}/command/next`) — the device pulls its next instruction

### 7. Authentication & Dashboard (`/dashboard`)

- Email/password registration and login with `student` and `teacher` roles
- JWT-style tokens signed with `itsdangerous` (`URLSafeTimedSerializer`), default TTL 7 days
- `GET /auth/me` resolves the current user from a `Bearer` token
- `static/auth_interceptor.js` attaches the token to outgoing requests automatically
- Role drives behavior — e.g. the NLP block-intent shortcut is teacher-facing

### 8. Bring Your Own Key

The OpenRouter key is a server-side setting (`OPENROUTER_API_KEY` in `.env`) used for every user. Browsers never hold or send one.

---

## Architecture

Two processes. Both must be running in development.

```
Browser
   │
   ▼
Flask frontend (port 3000)
   ├── serves HTML templates + static JS (no build step)
   └── proxies /api/* and /auth/*  ──────►  FastAPI backend (port 8123)
                                                ├── OpenRouter (all LLM calls)
                                                ├── Playwright → headless Chromium → Blockzie
                                                ├── arduino-cli → compile / flash
                                                ├── subprocess → python / node / g++
                                                └── SQLite (stembotix.db, teacher.db)
```

In production the same Flask proxy runs under gunicorn; nginx fronts it and the backend stays on 127.0.0.1.

**Route double-mounting**: several routers are registered twice — once with a `/api` prefix and once without. Check the `include_router` calls in `app/app.py` before adding a route.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | FastAPI 0.115, Uvicorn, Python 3.10+ |
| Frontend | Flask 3.1, Gunicorn, plain ES modules |
| Database | SQLite via SQLAlchemy 2.0 |
| LLM gateway | OpenRouter (via async `httpx`) |
| Auth | `itsdangerous` signed tokens |
| Browser automation | Playwright 1.49 + Chromium |
| Speech-to-text | faster-whisper 1.1 |
| Text-to-speech | edge-tts 6.1 |
| Firmware toolchain | arduino-cli |
| Editor | CodeMirror (Programming Lab), custom textarea (Firmware Studio) |

---

## Setup

### Prerequisites

- **Python 3.10 or newer** (the source uses `str | None` and `list[str]` syntax)
- **Node.js** — required to run JavaScript in the Programming Lab
- **gcc / g++** — required to compile C and C++ in the Programming Lab
- **ffmpeg** — audio conversion for the voice pipeline
- **arduino-cli** — required for Firmware Studio compile/upload
- **Chromium** — installed by Playwright, needed for Blockzie
- An **OpenRouter API key** — https://openrouter.ai/keys

On a headless Linux VPS you also need a virtual display:

```bash
apt install -y ffmpeg xvfb x11-utils chromium-browser
playwright install-deps chromium
```

### Local Development

**1. Clone and enter the project**

```bash
git clone <repo-url>
cd STEMbotix-AI-new
```

**2. Create the `.env` file** in the project root — see [Environment Variables](#environment-variables) below.

**3. Start the backend** (port 8123)

```bash
cd STEMai-backend
python -m venv venv
# Windows:
venv\Scripts\activate
# macOS/Linux:
source venv/bin/activate

pip install -r requirements.txt
playwright install chromium

python run.py
```

> **Important — Windows**: `run.py` is the only correct entry point. It forces a `ProactorEventLoop`, which is mandatory for `asyncio.create_subprocess_exec` to work on Windows. That's what Playwright, arduino-cli, and the Programming Lab executor all depend on. **Do not run `uvicorn` directly on Windows.**
>
> Convenience wrappers are provided: `start_backend.bat` and `start_backend.ps1`.

**4. Start the frontend** (port 3000) in a second terminal

```bash
cd STEMai-frontend
python -m venv venv
source venv/bin/activate    # or venv\Scripts\activate on Windows

pip install -r requirements.txt
python app.py
```

**5. Open** http://localhost:3000

Verify the backend independently at http://localhost:8123/health, and check model config at http://localhost:8123/api/health.

### Deploying on a VPS (no Docker)

Two systemd services behind nginx — see **[deploy/README.md](deploy/README.md)**
for the one-time setup, the zero-downtime cutover, and the diagnostics.

```bash
deploy/deploy.sh      # pull, install, restart, health-check, LLM self-test
```

### Environment Variables

Copy `.env.example` to `.env` in the project root and fill it in — both
services read that one file. The must-set values:

```bash
OPENROUTER_API_KEYS=sk-or-v1-...,sk-or-v1-...   # pool; one is picked at random per
                                         # request. Students never supply a key.
AUTH_SECRET=<python3 -c "import secrets; print(secrets.token_urlsafe(48))">
APP_DB=/path/to/repo/data/teacher.db     # must survive deploys
```

Everything else has a working default; `.env.example` documents each one.

> ⚠️ **Never commit `.env`.** With `APP_ENV=production` the backend refuses to
> start unless `AUTH_SECRET` is set to a real value.

> **Models are not configured.** `CHAT_MODEL` and friends are empty on purpose.
> Free-tier slugs get retired constantly — a pinned one returns 404 and looks
> exactly like an outage, which is what used to take this app down. Instead
> `STEMai-backend/app/model_pool.py` refreshes OpenRouter's live catalogue every
> 15 minutes, keeps only the free text-out chat models, and orders them by
> measured latency (seeded from the public
> [free-model-pulse](https://github.com/mohabdelkarim/free-model-pulse)
> benchmark). Models that 404/403/429/time out are benched automatically.
> Set `CHAT_MODEL` only to *prefer* a model — the live pool still backs it up.
> `GET /api/health` shows the current pool and per-model latencies.

---

## Project Structure

```
STEMbotix-AI-new/
├── STEMai-backend/
│   ├── run.py                        # entry point — ProactorEventLoop fix for Windows
│   ├── app/
│   │   ├── app.py                    # app factory: routers, CORS, middleware, lifespan
│   │   ├── storage.py                # init_db() — creates tables on startup
│   │   ├── api/routes/
│   │   │   ├── auth.py               # /auth        — register, login, me
│   │   │   ├── chat.py               # /api/chat    — LLM chat + vision
│   │   │   ├── voice.py              # /api/voice   — STT + TTS
│   │   │   ├── firmware.py           # /api/firmware — codegen, compile, upload, OTA
│   │   │   ├── programming_lab.py    # /api/lab     — run code, terminal, AI helpers
│   │   │   ├── blockzie.py           # /blockzie    — Playwright editor control
│   │   │   ├── blockzie_generate.py  # /blockzie/generate_xml — AI → XML
│   │   │   ├── simulator.py          # /api/sim_ai  — circuit planner
│   │   │   ├── esp32_simulator.py    # /api/sim     — secondary simulator route
│   │   │   ├── iot.py                # /api/iot     — telemetry + command queue
│   │   │   └── agents.py             # /api/agent   — Blockzie program agent
│   │   ├── core/
│   │   │   ├── database.py           # SQLAlchemy engine — stembotix.db + teacher.db
│   │   │   ├── auth.py               # token issue/verify
│   │   │   ├── config.py, context.py, security.py, utils.py
│   │   ├── models/user.py            # User ORM — student/teacher roles
│   │   ├── services/firmware_service.py
│   │   ├── ai_planner.py             # circuit layout planner + component whitelist
│   │   ├── stemx_text_to_xml.py      # pseudo-code → Blockzie XML (regex engine)
│   │   ├── stemx_text_to_xml_ai_make.py
│   │   ├── stemx_engine_async.py     # Playwright driver
│   │   ├── voice_pipeline.py         # whisper + edge-tts
│   │   ├── tutor_orchestrator.py     # prompt assembly for the tutor
│   │   ├── vision_rules.py
│   │   └── router_openrouter.py      # OpenRouter client
│   ├── API_ROUTES.md                 # full endpoint reference
│   └── STEMbotix_API_Collection.postman_collection.json
│
├── STEMai-frontend/
│   ├── app.py                        # Flask: page routes + /api and /auth proxy
│   ├── templates/                    # index, ide, programming_lab, simulator, dashboard…
│   └── static/
│       ├── app.js                    # chat, UI routing, voice
│       ├── firmware.js               # Firmware Studio tab logic
│       ├── nlp_blockzie_intent.js    # client-side intent classifier
│       ├── auth_interceptor.js       # attaches bearer token
│       └── blockzie/                 # the block editor web app
│
├── deploy/                           # systemd units, nginx vhost, deploy.sh
├── nginx/stemai.conf
├── docs/esp32-simulator-internals.md
└── project_documentation.md
```

---

## API Reference

Base URL: `http://localhost:8123`. Full request/response shapes are in [STEMai-backend/API_ROUTES.md](STEMai-backend/API_ROUTES.md), and a Postman collection is at [STEMai-backend/STEMbotix_API_Collection.postman_collection.json](STEMai-backend/STEMbotix_API_Collection.postman_collection.json).

### Health & config

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Service liveness |
| GET | `/health` | Backend + auth + DB status |
| GET | `/api/health` | Adds active model routing and key status |
| GET | `/config` | Safe config dump (never exposes the secret key) |
| GET | `/debug/auth-test` | Confirms auth endpoints are reachable |

### Auth — `/auth`

| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/register` | `{ email, password, role }` → token |
| POST | `/auth/login` | `{ email, password }` → token |
| GET | `/auth/me` | Current user (requires `Authorization: Bearer …`) |

### Chat & voice — `/api`

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/chat` | Chat with optional image attachment |
| POST | `/api/voice` | Multipart audio upload → transcript + text + base64 MP3 reply |

### Programming Lab — `/api/lab`

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/lab/run` | Execute code (`python`, `javascript`, `c`, `cpp`) |
| POST | `/api/lab/terminal/start` | Start an interactive session |
| POST | `/api/lab/terminal/send` | Send stdin to a session |
| POST | `/api/lab/terminal/kill` | Terminate a session |
| POST | `/api/lab/agentic` | Generate code, run it, return code + output |
| POST | `/api/lab/generate/stream` | Streaming code generation |
| POST | `/api/lab/fix` | Repair code from an error message |
| POST | `/api/lab/explain` | Explain code for learners |
| POST | `/api/lab/chat` | Chat with editor buffer as context |
| GET | `/api/lab/health` | Lab subsystem status |

### Firmware Studio — `/api/firmware`

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/firmware/ai_generate` | Generate a sketch for a board/FQBN, dry-compiled |
| POST | `/api/firmware/push_code` | Compile + flash over serial |
| POST | `/api/firmware/ota_push` | Compile + push binary over WiFi |
| POST | `/api/firmware/register_device` | Register a board |
| POST | `/api/firmware/device_ping` | Device heartbeat |
| GET | `/api/firmware/devices` | List registered devices |

### Blockzie — `/blockzie`

| Method | Path | Purpose |
|---|---|---|
| POST | `/blockzie/open` · `/close` | Editor lifecycle |
| POST | `/blockzie/inject` · `/append` | Load program text |
| POST | `/blockzie/load_xml` | Load an XML workspace |
| GET | `/blockzie/export` | Export workspace as XML |
| POST | `/blockzie/stop` · `/clear` | Stop programs / clear workspace |
| POST | `/blockzie/remove_type` | Remove blocks of one type |
| GET | `/blockzie/debug_frames` | Frame debug info |
| POST | `/blockzie/generate` | Natural language → blocks |
| POST | `/blockzie/generate_xml` | Natural language → XML (also at `/api/blockzie/generate_xml`) |

### Block builder — `/api/blocks`

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/blocks/think` | Plan and write a program (teachers: setup; students: steps) |
| POST | `/api/blocks/place` | Teachers: compile and place the blocks |
| POST | `/api/blocks/explain` | Check my program: explain the canvas program, its problems and fixes |

### Simulator & IoT

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/sim_ai` | AI circuit planner → component + wire JSON |
| POST | `/api/sim` | Secondary simulator route |
| POST | `/api/iot/telemetry` | Ingest device readings |
| GET | `/api/iot/device/{id}/latest` | Latest reading |
| POST | `/api/iot/device/{id}/command` | Queue a command |
| GET | `/api/iot/device/{id}/command/next` | Device pulls next command |
| POST | `/api/agent/make` | Blockzie program agent |

### Frontend pages

| Route | Template |
|---|---|
| `/` | `index.html` — chat + NLP Blockzie intent |
| `/ide` | `ide.html` — Firmware Studio |
| `/programming-lab` | `programming_lab.html` |
| `/simulator` | `simulator.html` |
| `/esp32-simulator` | `Esp32 simulator.html` |
| `/blockzie` | `static/blockzie/index.html` (static, not a template) |
| `/blockzie_bridge` | `blockzie_bridge.html` |
| `/dashboard` | `dashboard.html` |
| `/iot` | IoT dashboard |

---

## Deployment

**Both services on a VPS.** systemd runs them; nginx fronts the frontend. See [deploy/README.md](deploy/README.md). Install the system packages listed in [Prerequisites](#prerequisites) — Blockzie needs Xvfb and Chromium, the voice pipeline needs ffmpeg, and the Programming Lab needs `g++` and `node`.

Before going live:

- Set a real `AUTH_SECRET` and rotate the OpenRouter key
- Set `APP_ENV=production` and `DEBUG=false`
- Restrict `ALLOW_ORIGINS` to your actual domain instead of `*`

---

## Troubleshooting

**`NotImplementedError` on Windows when compiling or running code** — you started the backend with `uvicorn` directly. Use `python run.py`; the ProactorEventLoop is required for async subprocesses.

**Any AI failure** — hit `GET /api/llm-selftest`. It makes one real call and reports the upstream status: 401 (bad key), 402 (no credits), 404 (`CHAT_MODEL` is not a real slug), 429 (rate limited). Free-tier slugs get retired often; verify at https://openrouter.ai/models.

**Blockzie won't open on a Linux server** — Chromium has no display. Install `xvfb` and `chromium-browser`, then run `playwright install-deps chromium`.

**Voice endpoint fails on the first call** — faster-whisper is downloading its ~150 MB model. Wait for it to finish; subsequent calls are fast.

**Firmware compile fails with "command not found"** — `arduino-cli` isn't installed or isn't on PATH on the server.

**Registered devices vanish after a restart** — the device registry is in-memory / a JSON file via `firmware_service.py`, so it doesn't survive a container restart. Known limitation.

---

## Known Limitations

- Device registry is not persisted across restarts
- Two separate SQLite files (`stembotix.db`, `teacher.db`) — introducing a third engine means updating `app/core/database.py` and the startup lifecycle
- No frontend build step: JS is served raw, no bundler, no transpilation
- Code execution in the Programming Lab runs on the host with the server's own privileges — there is no sandbox
