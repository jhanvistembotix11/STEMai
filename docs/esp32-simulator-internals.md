# ESP32 Simulator — Internal Working

This document explains how the **ESP32 Virtual Lab** works internally: the browser-side
circuit engine, the in-browser Arduino interpreter, the wiring/netlist model, and the
AI "Auto Build" pipeline that talks to the FastAPI backend.

> **Scope note.** The project actually contains *two* separate simulators:
> - **`/simulator`** → `simulator.html` + `static/simulator.js` — a generic **breadboard**
>   circuit simulator (battery, resistor, capacitor, transistor, diode…).
> - **`/esp32-simulator`** → `templates/Esp32 simulator.html` — the **ESP32 Virtual Lab**
>   documented here (ESP32 board + LEDs, sensors, servo, buzzer…).
>
> This document is about the **ESP32** one only.

---

## 1. High-level architecture

The important thing to understand: **the simulation runs entirely in the browser.**
The backend is used *only* for the optional "Auto Build" AI feature — it never simulates
anything. Once a project is on the canvas, everything (code execution, LED glow, sensor
reads, serial output) happens client-side in JavaScript.

```
┌───────────────────────────────────────────────────────────────────┐
│  Browser  (templates/Esp32 simulator.html — one big inline <script>)│
│                                                                     │
│   Palette ──drag──▶ Canvas (SVG components)                         │
│                      │                                              │
│                      ├─ wires[]  ← click-to-wire netlist            │
│                      │                                              │
│   Code editor ──Run──▶ preprocessArduino() → new Function()         │
│                      │      → setup()/loop() on a JS timer          │
│                      │                                              │
│                      ├─ buildSimAPI()  (digitalWrite, analogRead…)  │
│                      ├─ applyPinOutput()  → LED/motor/servo visuals │
│                      └─ Serial monitor panel                        │
│                                                                     │
│   "Auto Build" ─POST /api/sim_ai─┐                                  │
└──────────────────────────────────┼──────────────────────────────────┘
                                    ▼
                     Flask frontend proxy (port 3000)
                                    ▼
                     FastAPI backend (port 8123)
                       → esp32_simulator.py
                       → OpenRouter LLM  → validated project JSON
```

### Files involved

| File | Role |
|---|---|
| `STEMai-frontend/templates/Esp32 simulator.html` | The **entire** ESP32 simulator — UI, SVG components, interpreter, AI client. One inline `<script>` from ~line 1074. |
| `STEMai-frontend/static/auth_interceptor.js` | Only external JS the page loads (auth token injection). |
| `STEMai-frontend/app.py` | Serves the page at `/esp32-simulator`; proxies `/api/*` → backend. |
| `STEMai-backend/app/api/routes/esp32_simulator.py` | Answers `POST /api/sim_ai` (and `/api/sim`): the LLM prompt, the component/pin catalogue, and the validation + wiring repair of the returned project (see §8). |

---

## 2. Frontend state model

All state lives in a handful of module-level variables in the inline script:

```js
let components = [];   // placed parts: {id, type, x, y, state, ...}
let wires = [];        // netlist edges: {id, fromComp, fromPin, toComp, toPin}
let esp32Pins = {};    // runtime pin state: { "5": {mode, value}, ... }
```

- **`components`** — every part dropped on the canvas. Each has a unique `id`, a `type`
  (matching a key in `COMPONENT_DEFS`), canvas coordinates `x/y`, and a per-type runtime
  `state` (e.g. an LDR's light level, a potentiometer's position).
- **`wires`** — the **netlist**. Each wire is an undirected edge between two
  `(component, pin)` endpoints. This array *is* the electrical model.
- **`esp32Pins`** — the live pin register updated by `pinMode` / `digitalWrite` /
  `analogWrite` during simulation.

### `COMPONENT_DEFS`

A catalogue (starts ~line 1111) describing every supported part: its `label`, canvas
`width`/`height`, and **pin layout** — each pin has an `id`, a `label`, an `x/y` offset
(where the pin sits on the SVG so wires can attach), and a `type`
(`power`/`gnd`/`gpio`/`analog`/`uart`/`special`). Example — the ESP32 lists all 25 usable
pins (`3V3`, `GND1`, `34`, `5`, `21`, …) at fixed offsets down both sides of the board.

This one structure drives three things: the palette icons, the on-canvas SVG rendering,
and the legal set of wire attachment points.

---

## 3. Rendering the circuit (SVG)

Each component is drawn as **inline SVG**, not images. There is a dedicated draw function
per part — `drawESP32()`, `drawLED()`, `drawMotor()`, `drawServo()`, `drawBuzzer()`,
`drawUltrasonic()`, `drawDHT()`, etc.

- `createComponentElement(comp)` wraps the SVG in a positioned `<div>` and wires up drag,
  select, and per-pin click handlers.
- The draw functions are **state-aware**: e.g. `drawLED()` renders a glow when the LED is
  lit; `drawMotor()` shows `SPIN`/`IDLE`; `drawServo()` rotates the horn to the current
  angle. When a pin changes during simulation, `updateComponentVisual(compId)` re-renders
  just that component's SVG so the picture reflects the electrical state.
- Sensors get interactive controls injected: `addSensorSlider()` (potentiometer, LDR,
  ultrasonic distance) and `addDHTControls()` (temperature/humidity). Buttons get press
  handlers via `attachComponentBehavior()`. These let the student *drive inputs* while the
  code is running.

---

## 4. Wiring / the netlist

Wiring is manual, click-to-wire:

1. Pick the wire tool (`selectTool('wire')`).
2. `handlePinClick(compId, pinId)` records the first endpoint, then the second.
3. `createWire(fromComp, fromPin, toComp, toPin)` pushes an edge into `wires[]` and calls
   `drawWire()`.

Rendering:
- `getPinPosition(compId, pinId)` resolves a pin's absolute canvas coordinate from the
  component's `x/y` plus the pin offset in `COMPONENT_DEFS`.
- `createWirePath(from, to)` builds an SVG Bézier path; wires are colour-cycled from
  `WIRE_COLORS`.
- `redrawWires()` re-routes every wire after a component is dragged.

Guards: you can't connect a pin to itself, and duplicate connections are rejected
(reported to the serial log as warnings).

**The netlist is queried at simulation time** by helper functions that walk `wires[]`:
- `findConnectedComponent(pin, type)` / `findConnectedComponentByPins(pins, type)` —
  "what part of this type is wired to this ESP32 pin?"
- `findAllConnectedToPin(pin)` — every endpoint electrically joined to a pin.

That traversal is how a `digitalWrite(5, HIGH)` knows *which* LED to light.

---

## 5. The in-browser Arduino interpreter

This is the heart of the simulator. There is **no compiler and no server** — Arduino C++
is transpiled to JavaScript with regex and executed with `new Function`.

### 5.1 Run flow

`runSimulation()` → `verifyWiring()` (§6) → `_startSimulation(code)` → `parseAndRun(code)`:

```js
function parseAndRun(code) {
  const simAPI = buildSimAPI();               // the fake Arduino stdlib
  const jsCode = preprocessArduino(code);      // C++ → JS
  const fnBody = jsCode + '... return { setup, loop };';
  const fn     = new Function(...Object.keys(simAPI), fnBody);
  const result = fn(...Object.values(simAPI)); // inject API as locals
  runProgram(result, simRunId);                // async: await setup(), then await loop() forever
}
```

The sketch's `setup`/`loop` become real JS functions. The simulated Arduino API
(`Serial`, `pinMode`, `digitalWrite`, …) is passed in as function arguments, so inside the
sketch those names just resolve to the injected implementations.

### 5.2 `preprocessArduino()` — the C++→JS transpiler

A sequence of regex rewrites (starts ~line 3262), roughly:

- Strip `#include` / `#pragma`. `#define NAME value` becomes `const NAME = value`; macros with
  arguments and bare flags are dropped. `const int x` becomes `const x`; `static`/`volatile` go.
- Map constants: `HIGH→1`, `LOW→0`, `INPUT/OUTPUT/INPUT_PULLUP→` string tokens,
  `PI→Math.PI`, etc.
- Turn typed declarations into `let`: `int x = …` → `let x = …` (handles `unsigned long`,
  `uint8_t`, `float`, `String`, fixed-size arrays `int a[8]` → `new Array(8).fill(0)`…).
- Convert function signatures: `void foo(` → `function foo(`, and the same for
  `int/float/bool` returning functions (including `setup`/`loop`).
- Rewrite C casts: `(int)x` → `Math.trunc(x)`, `(float)x` → `Number(x)`.
- Unwrap the `F()` flash-string macro in `Serial.print`.
- Last, make delays real: every sketch function becomes `async function`, and `await` goes in
  front of every `delay(` and every call to one of the sketch's own functions (they may delay).

It's deliberately a *best-effort* translator for the beginner subset — not a real C++
parser. Pointers, classes, and libraries are out of scope (the AI planner is told to only
emit this subset — see §8).

### 5.3 The loop timer

`runLoop(runId)` is an async loop: `await loopFn()`, then wait out the rest of
`LOOP_MIN_MS` (100 ms), so a loop with no `delay()` runs ~10 times a second and a loop that
delays runs at its own pace. It counts consecutive errors and aborts after `MAX_LOOP_ERRORS` (10).

`delay(ms)` returns a promise that resolves after `ms` real milliseconds; `await` pauses only
the sketch, never the page, so `while (true) { delay(1000); }` no longer freezes the tab (a
`while (true) {}` with no delay still does). Stop bumps `simRunId`; a delay from the old run
then rejects with `SIM_STOPPED`, which ends that run quietly. `millis()`/`micros()` and the
Serial Monitor clock use real time since Run (`simStartMs`).

### 5.4 `buildSimAPI()` — the simulated standard library

Returns an object whose keys are injected as the sketch's globals (starts ~line 3356):

| Arduino call | Simulated behaviour |
|---|---|
| `Serial.begin/print/println/printf/write` | Writes to the on-screen serial monitor (`serialLog`), sets the baud display. `printf` uses a small `sprintfSim()`. Input methods (`read`, `available`) are stubs. |
| `pinMode(pin, mode)` | Records `esp32Pins[pin].mode`. |
| `digitalWrite(pin, val)` | Sets `esp32Pins[pin].value` and calls `applyPinOutput(pin, val)` to update wired components. |
| `analogWrite/ledcWrite` | Treated as PWM: value scaled to a 0–1 fraction, `applyPinOutput(pin, frac, analog=true)` (e.g. LED brightness / motor speed). |
| `digitalRead(pin)` | `readDigitalPin(pin)` — reads a wired button's pressed state, etc. |
| `analogRead(pin)` | `readAnalogPin(pin)` — reads a wired potentiometer / LDR / sensor's virtual value (0–4095). |
| `servoWrite`, `tone/noTone`, `getDistance`, `dhtReadTemp/dhtReadHumidity` | Higher-level helpers for the servo, buzzer (Web Audio via `playBuzzerSound()`), ultrasonic, and DHT11. |

### 5.5 Output ↔ visual coupling

`applyPinOutput(pin, val, analog)` is the bridge from *code* to *picture*: it uses the
netlist helpers to find every component wired to `pin` and updates their runtime state +
SVG (LED on/glow, motor SPIN, buzzer sound, servo angle). Conversely `readDigitalPin` /
`readAnalogPin` pull values *from* the interactive sensor controls back into the running
code. That closed loop — sensors → code → actuators — is what makes it feel like a real
board.

---

## 6. Wiring verification

Before running (and via the **🔌 Check Wiring** button), `verifyWiring(code)`
(starts ~line 2733) does **static analysis**: it scans the sketch for the pins it uses and
checks the netlist contains the connections those pins imply (e.g. an LED driven on GPIO 5
must have its anode→resistor→GPIO 5 and cathode→GND path present). It returns
`{passed, errors, warnings}`. `checkWiringManually()` + `showWiringModal()` present the
result and can gate the run. This catches the classic beginner mistake of writing correct
code but forgetting a ground wire.

---

## 7. AI "Auto Build" pipeline

The one place the backend is involved. Flow (`autoBuildFromPrompt()`, ~line 3941):

1. **Fetch** — `_agentFetch(prompt)` does
   `POST {API_BASE}/api/sim_ai` with `{ mode: 'agent_build', prompt }`
   (`API_BASE = window.API_BASE || window.location.origin`, 50 s timeout). It expects
   `{ project: {...} }` back.
2. **Apply** — `_agentApply(project)` wipes the canvas, then:
   - spawns each `project.components[]` entry at its `x/y`,
   - recreates every `project.connections[]` edge via `connectAIWire()`, which resolves
     endpoints with `findComponentByTypeAndIndex(type, index)` (the `index` disambiguates
     the *n*-th LED, etc.),
   - loads `project.code` into the editor (handling JSON-escaped `\n`).
3. **Verify + auto-fix** — runs `verifyWiring()`; if it fails, `_agentAutoFix()` repairs
   common wiring gaps, then verifies again.
4. **Guide** — `_agentGuide()` shows the project's `steps`/`title`, switches to the code
   tab, and prompts the user to press ▶ Run.

So the AI produces a *plan* (parts + netlist + code); the browser engine is still what
places, wires, and simulates it.

---

## 8. Backend: who answers `/api/sim_ai`

`STEMai-backend/app/api/routes/esp32_simulator.py`, registered in `app/app.py` without a prefix
(its routes spell out `/api/sim_ai` and the alias `/api/sim`).

> History: an older pair, `simulator.py` + `ai_planner.py`, also declared `POST /api/sim_ai` and,
> being registered first, answered instead (FastAPI: first registered wins). Its catalogue named
> the resistor's pins `a`/`b` while the page uses `p1`/`p2`, so every resistor wire the AI drew
> came back "Invalid pin". It was unregistered and removed in December 2026.

`sim_ai` with `mode: "agent_build"`:

1. `SYSTEM_PROMPT`: return **only** JSON, using the component types and pin ids of
   `COMPONENT_CATALOGUE` (the same ids as the page's `COMPONENT_DEFS`), only the board's GPIOs
   (GPIO 2 is not on it), and the same pins in the code as in the wiring.
2. `_chat_json()` calls `chat_with_fallback(..., accept=<parses as JSON>)`: a model that
   answers with broken JSON counts as failed and the next model is tried.
3. `_validate_and_repair()`:
   - drops unknown component types, fills default positions, inserts an `esp32` if missing;
   - maps pin names models invent onto real ids (`_pin_alias`: resistor `a`/`b` → `p1`/`p2`,
     `GPIO19` → `19`, `GND` → `GND1`, motor `+`/`-` → `pos`/`neg`, …), then drops connections
     whose pins are still not real;
   - `_complete_leds()`: finishes half-wired LEDs (anode → resistor → GPIO, cathode → `GND1`),
     using the GPIO the sketch's `pinMode(..., OUTPUT)` drives. If that pin is not on the board
     it guesses nothing and leaves it for Check Wiring.
4. Returns `{ project }`, or `{ error }` with a non-2xx status.

`mode: "chat"` answers free-form questions as `{ reply }`.

The response contract the frontend relies on is `data.project` with
`{ title, description, components[], connections[], code, steps[], hardware_suggestion }`.

---

## 9. Serial monitor & persistence

- **Serial monitor** — `serialLog(msg, type)` appends timestamped lines to `#serial-output`
  with severity styling (`out`/`info`/`warn`/`err`). All `Serial.*` output and engine
  diagnostics flow here. `clearSerial()` empties it.
- **Persistence** — `saveProject()` serialises `components` + `wires` + code to JSON for
  download; `loadProjectFile()` / `loadProject(data)` restore a saved workspace.
  `switchTab()`, `updatePinInfoTable()` manage the side panels.

---

## 10. Notable quirks & gotchas

1. **One backend, one page: keep the pin ids in step.** `COMPONENT_CATALOGUE` in
   `esp32_simulator.py` and `COMPONENT_DEFS` in the page must use the same pin ids, or AI
   connections are dropped as invalid. Check both when adding a part.
2. **Check which handler runs before debugging one.** Two routers once both answered
   `/api/sim_ai` (§8). `[r.endpoint.__module__ for r in app.routes if r.path == "/api/sim_ai"]`
   lists them.
3. **Free models are unreliable.** Any of them may return broken JSON, nothing, or time out; the
   pool skips and benches them, but a request can still fail when every model is busy. Retry.
4. **Not a real MCU.** `delay()` really waits, but timing is the browser's (milliseconds, not
   microseconds); precise PWM, interrupts and `micros()` loops won't behave like hardware, and a
   `while (true) {}` with no delay freezes the tab. The interpreter is a beginner-subset
   transpiler, not a C++ engine.
5. **`Esp32 simulator.html` is one ~178 KB file.** UI, styles, SVG, interpreter, and AI
   client all live inline — there is no build step, so edits are immediate but the file is
   large to navigate. Function landmarks: interpreter ~3219–3520, sim API ~3356,
   AI pipeline ~3941–4096, component draws ~1395–2060.

---

*Generated as a study/reference doc for the ESP32 Virtual Lab section of STEMbotix-AI.*
