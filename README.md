# DSH-Glide

**Skydive-inspired screen observation, transparent desktop canvas annotation, virtual cursor preview, and Guardian-protected computer use for [DeepSeek Harness (DSH)](https://github.com/deepseek-ai).**

[中文文档](./README.zh.md)

![DSH-Glide Per-Pixel Alpha Visual Engine](./docs/assets/visual-preview.png)

---

## Why DSH-Glide?

Traditional computer-use plugins work as a black box: take a screenshot, silently hijack your mouse, and click blindly. **DSH-Glide** brings the interactive desktop-companion paradigm to DeepSeek Harness while staying 100% open-source, clean-room, and zero-bloat:

| Capability | Classic MCP Screenshot/Click | **DSH-Glide** |
|---|---|---|
| Screen awareness | Raw full-screen dump | DPI-aware capture + region crop + scale + optional coordinate grid |
| "Show me, don't touch" | Not supported | **Full-screen transparent click-through canvas** (highlight boxes & labels) |
| Mouse safety | Silently steals your cursor | **Smooth virtual cursor** + **Guardian two-phase confirmation** |
| Stuck keys / emergency abort | Risky on failure | **`InputGuard` down/up pairing** + topmost **TaskPill Stop** + `/stop` & `/resume` |
| Desktop footprint | Heavy Electron / browser | Lightweight native **Python 3 + Win32 Layered Window** (starts in <300ms) |
| DSH integration | External config | Native **Cordis bundle** + composer pill (`conversation.input.left`) |

---

## Architecture

```mermaid
flowchart LR
    DSH["DeepSeek Harness (Cordis Host)"]
    UI["Composer Pill & Popover (lib/client.js)"]
    Plugin["DSH-Glide Plugin (lib/index.js + lib/dsl.js)"]
    Bridge["Companion Bridge (Bearer Token HTTP)"]
    Comp["Windows Overlay Companion (Python 3 + Win32)"]
    Canvas["Transparent Click-Through Canvas & Virtual Cursor"]
    Guard["Guardian Two-Phase Confirm & TaskPill Stop"]
    Input["Win32 SendInput + InputGuard"]

    UI <-->|/dsh-glide/state,toggle,stop,resume| Plugin
    DSH <-->|glide_observe / annotate / control / session| Plugin
    Plugin <--> Bridge
    Bridge <-->|127.0.0.1 + 32B Bearer Token| Comp
    Comp --> Canvas
    Comp --> Guard
    Guard -->|Approved| Input
```

---

## Registered DSH Tools

Once enabled for the current session via the **Glide** pill in the DSH composer:

1. **`glide_observe`** — DPI-aware desktop or active-window capture (`jpeg` quality `82`, `maxDimension: 1280`) paired with a zero-dependency **Windows UIA COM MTA worker** (`uia: true` by default). Returns `observation_id`, `window` identity, `frame` (`scale_x`/`scale_y`), interactive `elements` (`@obsN:eM`, password fields redacted), and structured `noticeReason` fallback for text-only models.
2. **`glide_annotate`** — Draw non-blocking highlight boxes, text callouts (`text X,Y` uses **top-left / `nw` anchor**, ~24px tall — place labels above a box with `Y - 28`), glide the virtual cursor, or clear the transparent overlay without emitting any real mouse/keyboard input.
3. **`glide_control`** — Single-writer local `POST /batch` pipeline with idempotent `command_id` & `generation` safety. Supports semantic UIA commands (`invoke @obsN:eM`, `focus`, `set_value field="..." value="..."`, with automatic `fallback_click` when a control lacks a UIA pattern) alongside coordinate DSL (`move X,Y [instant|fast|normal|slow]`, `click`, `scroll`, `type`, `hotkey`, `selection`). Navigation/read actions (`move`, `scroll`, `focus`, `selection copy`) run confirm-free under the default 5-minute trust window; destructive actions always require independent local Guardian approval. Pass `observeAfter: true` to attach a settled screenshot via **DisplayFrameFence** in the same turn.
4. **`glide_session`** — Inspect companion status, update the floating `TaskPill` banner, trigger emergency `stop`, or `resume` after a stop.

---

## Compact Glide DSL

Instead of verbose nested JSON per click, models can send crisp, readable action scripts:

```text
box 420,260,320,64 #00d4ff
text 420,232 #00d4ff: Target Submit Button
move 580,292
click left 580,292
wait 200
type Hello from DSH-Glide
hotkey CTRL+S
selection copy
scroll -360
clear
```

---

## Security & Guardian Model

- **Session-gated by default**: Desktop control starts `off` until explicitly enabled from the DSH composer pill.
- **Two-phase confirmation (`guardian: "confirm"`) & Session Trust Window**:
  1. The virtual cursor glides to the target coordinate.
  2. A compact `Confirm / Cancel` review bar appears next to the target.
  3. Real `SendInput` fires **only** after explicit approval; concurrent overlapping checks are rejected (`409 GuardianBusy`).
  4. **Trust window (`guardianTrustSeconds`, default `0`)**: Set a session trust window (`0–3600s`, configurable in `cordis.patch.yml` or directly from the Glide composer popover: `Per-step / 1m / 5m / 10m`) so one confirmation covers the rest of a multi-step batch. Emergency `/stop` or disabling Glide clears the window immediately. Switch to `guardian: "auto"` for zero-prompt runs.
- **Stuck-input protection (`InputGuard`)**: Every `down` transition is tracked; emergency `/stop` or TaskPill **Stop** cancels pending checks, releases every held button/key in reverse order, and clears annotations.
- **Loopback-only IPC**: The companion binds strictly to `127.0.0.1` on an ephemeral port with a per-launch 32-byte random Bearer token compared via constant-time HMAC digest.

---

## Quick Start

### 1. Try the Live Desktop Overlay Demo (Safe Dry-Run)

No DSH restart required — see the transparent canvas, virtual cursor, TaskPill, and Guardian bar on your Windows desktop right now (dry-run mode emits zero real clicks):

```powershell
python scripts/demo_overlay.py
```

### 2. Install into DeepSeek Harness

- **DSH Desktop (Electron)**: Open **Settings → Plugins → Install**, and enter the local junction link:
  - `link:D:/Projects/dsh-glide` *(recommended for live development — creates a junction so edits apply immediately without copying files; use `npm pack` + `.tgz` for distributable snapshots)*
  *(Note: the `desktop` profile is managed exclusively by the Electron app, so `dsh plugin --profile desktop` is intentionally blocked by the CLI.)*
- **DSH Web profile (CLI)**:

```powershell
dsh plugin --profile web add link:D:\Projects\dsh-glide
```

Then restart/reload DSH and click the **Glide** pill on the left side of the conversation composer.

### 3. Run Automated Tests

```powershell
# Python companion unit & headless HTTP tests
python -m unittest discover -s tests -v

# Node.js DSL, Cordis plugin & live companion integration tests
node --test tests/dsl.test.mjs tests/plugin.test.mjs
```

---

## Voice Input (Offline & Cloud STT)

Click the **microphone** button next to the **Glide** pill in the DSH composer to speak directly into your conversation:
- **Zero-dependency Windows capture**: Pure Win32 `winmm.dll` 16 kHz mono PCM recording with live RMS audio level driving the 4-bar frosted `TaskPill` waveform.
- **Pluggable transcription**:
  - **Offline local**: Uses `faster-whisper` automatically (set `GLIDE_WHISPER_MODEL=small` or a local model directory; optionally set `HF_ENDPOINT` for mirror acceleration).
  - **OpenAI-compatible API**: Set `GLIDE_STT_URL` (e.g. `https://api.openai.com/v1/audio/transcriptions`) and `GLIDE_STT_KEY` (+ optional `GLIDE_STT_MODEL`) for zero-download cloud transcription.
- **Native composer injection**: Inserts transcripts directly at the cursor via DSH's `inputActions.captureInsertion()` / `insertText()`, with automatic clipboard fallback.

## Requirements

- **OS**: Windows 10 / 11
- **Node.js**: `>= 22` (zero runtime npm dependencies)
- **Python**: `>= 3.10` with `Pillow` (`PIL`) and `tkinter` (standard Windows Python installer)

## Roadmap

- [x] **Phase 1**: Transparent Win32 click-through overlay, virtual cursor, TaskPill, Guardian two-phase confirmation + session trust window, `InputGuard` `SendInput`, DSH Cordis plugin & composer pill
- [x] **Phase 2**: Skydive-grade per-pixel alpha Win32 visual engine (minimal collaborative cursor, frosted glass TaskPill & Guardian cards) + pluggable Win32 voice capture & STT composer injection
- [x] **Phase 3 (v0.3.0–v0.3.1 Speed & Authority)**: Reusable Win32 GDI fast capture + `DisplayFrameFence`, single-HTTP `/batch` pipeline, single-writer `ActionScheduler` + `generation`/`command_id` idempotency, global double-Esc stop, physical takeover pause & local-only Guardian input verification
- [x] **Phase 4A (v0.4.0 Semantic Grounding)**: `WindowIdentity`, 64 MiB `FrameStore`, zero-dependency `ctypes` COM MTA `UIAWorker`, semantic DSL (`invoke`/`focus`/`set_value`), password redaction & high-risk target approval
- [ ] **Phase 4B (v0.4.1–v0.6.0)**: Conditional batch (`wait_for` / `assert`), WGC window privacy mode + local OCR, and optional in-DSH Gemini Live full-duplex voice mode

## License

[MIT](./LICENSE)
