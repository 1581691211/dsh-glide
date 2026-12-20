# DSH-Glide

<p align="center">
  <a href="./README.md">简体中文</a> · <b>English</b>
</p>

**Skydive-inspired AI desktop collaboration layer for [DeepSeek Harness (DSH)](https://github.com/deepseek-ai): bringing Skydive-style live screen observation, transparent click-through canvas annotations, smooth virtual cursor preview, pixel-tight target-window framing, and interruptible computer use natively to DSH.**

![DSH-Glide Live Cross-Window Demo](./docs/assets/demo.gif)

<details>
<summary>Visual Engine Preview (Per-Pixel Alpha Cursor, Bilingual TaskPill & Guardian Card)</summary>

![DSH-Glide Per-Pixel Alpha Visual Engine](./docs/assets/visual-preview.png)

</details>

---

## 30-Second Quick Start

1. Open **DSH Desktop → Settings → Plugins → Install**, and enter:
   ```text
   github:1581691211/dsh-glide
   ```
   *(Web profile CLI: `dsh plugin --profile web add github:1581691211/dsh-glide`; requires Windows 10/11 + Python 3.10+ + `pip install Pillow`)*
2. Click the **Glide** pill on the left side of the DSH composer to enable it for the current session.
3. Try any of these 3 prompts right away:
   - **Guide Mode (annotate only, zero input)**: `"Observe the active window, highlight the Save/Export button on the transparent canvas with a callout, and don't click it."`
   - **Collaborate Mode (approve key actions)**: Switch to **Two-Phase Confirm** in the menu, then ask `"Switch to Notepad and paste a clean summary of today's notes after I confirm."`
   - **Auto Mode (continuous run, Double-Esc instant stop)**: `"Switch to Notepad, highlight the editor area in cyan, and paste this checklist into it."`

---

## Three Desktop Collaboration Modes

| Mode | User Experience | Underlying Mechanism |
|---|---|---|
| **Guide Mode** | AI highlights targets and explains steps on the transparent canvas — **never touches mouse or keyboard** | `glide_annotate` (read-only click-through overlay) |
| **Collaborate Mode** | AI previews the next move with the virtual cursor and opens a **Guardian** card so you approve key actions | `guardian: "confirm"` + 300s trust window + high-risk gate |
| **Auto Mode** | AI runs multi-step cross-window tasks smoothly, frames the active target window in yellow, restores your cursor, and **stops instantly on Double-Esc** | `guardian: "auto"` + mouse-free UIA first + `sessionController.cancel` |

---

## Why DSH-Glide? (Skydive-Inspired, Built Natively for DSH)

> **Inspired by Skydive**: If you love **Skydive**'s interactive desktop-companion experience — transparent click-through canvas callouts, visible virtual-cursor previews, and instant human takeover — **DSH-Glide** brings that paradigm natively to **DeepSeek Harness (DSH)** as a 100% independent, clean-room MIT open-source plugin, enhanced with Windows UIA semantic grounding, single-turn mixed `/batch` speed, DWM pixel-tight target framing, and Guardian safety controls.

Traditional computer-use plugins work as a black box: take a screenshot, silently hijack your mouse, and click blindly. **DSH-Glide** brings the Skydive-style desktop-companion paradigm to DeepSeek Harness while staying lightweight and zero-bloat:

| Capability | Classic MCP Screenshot/Click | **DSH-Glide** |
|---|---|---|
| Screen awareness | Raw full-screen dump | DPI-aware capture + Windows UIA semantic tree (`@obsN:eM`) + auto 100px grid for Chromium/Electron apps |
| "Show me, don't touch" | Not supported | **Full-screen transparent click-through canvas** (pixel-exact UIA boxes & labels + **glowing yellow target-window frame**) |
| Mouse visibility & safety | Silently steals your cursor | **Smooth virtual cursor with click ripple** + **pointer auto-restore** + **global Double-Esc agent-turn stop** + opt-in **Guardian two-phase confirmation** |
| Cross-window speed | Separate round-trips per step | **Mixed `POST /batch`**: `activate` + `observeAfter` (screenshot + UIA `@obsN:eM`) + combined `box`/`text`/`focus`/`paste`/`clear` |
| Bilingual native UX | English-only overlay | DSH composer UI, desktop **TaskPill**, and **Guardian cards** auto-localize between Chinese and English (`GLIDE_LANG` override supported) |
| Stuck keys / emergency abort | Risky on failure | **`InputGuard` down/up pairing** + topmost **TaskPill Stop** + `/stop` & `/resume` |
| Desktop footprint | Heavy Electron / browser | Lightweight native **Python 3 + Win32 Layered Window** (zero npm runtime deps) |
| DSH integration | External config | Native **Cordis bundle** + composer pill & voice mic (`conversation.input.left`) |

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

1. **`glide_observe`** — DPI-aware desktop or active-window capture (`jpeg` quality `82`, `maxDimension: 1280`) paired with a zero-dependency **Windows UIA COM MTA worker** (`uia: true` by default). Automatically overlays a subtle 100px coordinate ruler (`grid: "auto"`) when a Chromium/Electron window exposes `<= 6` UIA controls, and optionally lists visible desktop windows (`includeWindows: true`). Returns `observation_id`, `window` identity, `frame` (`scale_x`/`scale_y`), interactive `elements` (`@obsN:eM`, password fields redacted), and structured `noticeReason` fallback for text-only models.
2. **`glide_annotate`** — Draw pixel-accurate highlight boxes and callouts on the transparent click-through canvas. Supports semantic UIA element targeting (`box @obsN:eM #22d3ee`, `text @obsN:eM #22d3ee: Label` — snaps directly to exact `rect_px` and auto-places labels without top-edge clipping) as well as explicit physical coordinates (`text X,Y` top-left / `nw` anchor), cursor glide, and `clear`, without emitting any real mouse/keyboard input.
3. **`glide_control`** — Single-writer local `POST /batch` pipeline with idempotent `command_id` & `generation` safety. Supports cross-window `activate`, atomic UTF-16 clipboard `paste`, semantic UIA commands (`invoke @obsN:eM`, `focus`, `set_value field="..." value="..."`, with automatic `fallback_click` when a control lacks a UIA pattern), mixed canvas annotations, and coordinate DSL (`move X,Y [instant|fast|normal|slow]`, `click`, `scroll`, `type`, `hotkey`, `selection`). Runs confirmation-free by default (`guardian: "auto"`) with visible virtual-cursor glide + click ripple, while staying interruptible at any moment via Double-Esc or TaskPill Stop (optional `--takeover` enables mouse-move pause); opt in to `guardian: "confirm"` for two-phase local approval. Pass `observeAfter: true` to attach a settled screenshot and UIA elements via **DisplayFrameFence** in the same turn.
4. **`glide_session`** — Inspect companion status & recent audit timeline (`state`), run environment diagnostics (`doctor`), or trigger emergency `stop` (enable and resume from the DSH web client menu).

---

## Compact Glide DSL

Instead of verbose nested JSON per click, models can send crisp, readable action scripts:

```text
activate title="Antigravity"
box 420,260,320,64 #00d4ff
text 420,232 #00d4ff: Target Submit Button
move 580,292 fast
click left 580,292
paste "Multi-line UTF-8 text\npasted atomically in 50ms!"
hotkey CTRL+ENTER
scroll -360
clear
```

---

## Security & Threat Model

- **Session-gated by default**: Desktop control starts `off` until explicitly enabled from the DSH composer pill.
- **First-run execution mode chooser (remembered across sessions)**:
  - The first time you click the **Glide** pill to turn it on, DSH-Glide asks you once to pick your preferred default mode (`Smooth Auto` vs `Two-Phase Confirm`), remembers it in `~/.dsh/dsh-glide-prefs.json`, and never interrupts again (you can switch anytime from the menu or override via `cordis.patch.yml`).
- **Smooth Auto (`guardian: "auto"`)**:
  - Batches execute confirmation-free with a visible virtual-cursor glide (120ms `fast` default), cyan click ripple, and topmost `TaskPill` indicator (auto-localized to match DSH / Windows UI language; override with `GLIDE_LANG=en|zh`).
  - **Non-intrusive control & global Double-Esc stop**: Native controls use mouse-free Windows UIA; coordinate clicks settle briefly (~25ms) and restore your hardware pointer when you haven't moved it yourself, leaving the Glide virtual cursor visible. Double-tapping `Esc` (via `WH_KEYBOARD_LL`) or clicking TaskPill **Stop** immediately revokes companion authority, blocks all subsequent companion endpoints, **cancels the active DSH agent turn via `sessionController.cancel`**, hides the virtual cursor and target border, and releases all held keys (optional `--takeover` flag enables pause-on-mouse-move if desired).
  - **Window-bound batches, coordinate bounds checks & deadline revocation**: Every `/batch` binds to the latest observed target `WindowIdentity` (`HWND + PID + process creation time`, updated only on explicit `activate`), aborting with `stale_target` if foreground focus drifts between observation and execution **or** if click coordinates fall outside the bound window rectangle (`reason: "target_outside_window"`). The server-side `deadline_ms` budget also clamps Guardian review and re-checks before trusting or injecting input, preventing late post-deadline execution.
- **Two-Phase Confirm (`guardian: "confirm"`)**:
  - The virtual cursor glides to the target and opens a local-hardware-verified `Confirm / Cancel` card (`GetCurrentInputMessageSource` rejects synthetic/scripted approvals).
  - **Session trust window (`guardianTrustSeconds`, default `300s`)**: One approval covers subsequent low-risk steps in the same session, while destructive/high-risk hotkeys or UIA target names prompt independently.
- **Stuck-input protection (`InputGuard`) & Password Redaction**: Every `down` transition is tracked and released in reverse order on `/stop`, TaskPill **Stop**, or cross-session ownership handoff; UIA password fields are redacted before returning to the model.
- **Hardened loopback IPC**: The companion binds strictly to `127.0.0.1` on an ephemeral port, authenticates `POST` endpoints and `GET /state` with a per-launch 32-byte random Bearer token (constant-time HMAC), enforces a 64 KiB body cap, **rejects any browser `Origin` header and foreign `Host` header (anti-DNS-rebinding)**, and sets `Cache-Control: no-store` / `X-Content-Type-Options: nosniff`.
- **Privacy & Data Flow**: Screenshots and Windows UIA element trees are sent to the model provider you configured in DSH (never to any third-party DSH-Glide server). Optional experimental cloud STT sends recorded audio only to the `GLIDE_STT_URL` endpoint you configure.
- **Known Limitations**:
  - **OS**: Windows 10 (build 2004+ recommended for `WDA_EXCLUDEFROMCAPTURE` clean screenshots) / Windows 11 only.
  - **UIPI / UAC**: Windows blocks `SendInput` against elevated/admin windows and the UAC Secure Desktop unless running elevated.
  - **Hover menus & clipboard**: Auto-restoring the pointer after coordinate clicks may close hover-sensitive submenus; `paste` replaces clipboard text (`CF_UNICODETEXT`).
  - **Voice input**: Marked **Experimental**; requires local `faster-whisper` model download or a configured `GLIDE_STT_URL`.

---

## Quick Start

### 1. Run Environment Doctor & Try the Live Overlay Demo

Verify Python, `Pillow`, `tkinter`, DPI awareness, and UIA in one command (also available inside DSH via the **Doctor** button in the Glide menu or `glide_session({ action: "doctor" })`):

```powershell
npm run doctor
# or: python -m companion.doctor
```

See the transparent canvas, virtual cursor, TaskPill, and Guardian bar on your Windows desktop right now (safe dry-run mode emits zero real clicks):

```powershell
python scripts/demo_overlay.py
# Record a lightweight README/demo GIF (showcase or --mode live):
python scripts/record_demo_gif.py
```

### 2. Install into DeepSeek Harness

- **DSH Desktop (Electron) — from GitHub (Recommended)**: Open **Settings → Plugins → Install**, and enter:
  - `github:1581691211/dsh-glide`
- **DSH Desktop — local development junction**:
  - `link:/path/to/dsh-glide` *(mounts a local checkout directly without copying files)*
  *(Note: the `desktop` profile is managed exclusively by the Electron app, so `dsh plugin --profile desktop` is intentionally blocked by the CLI.)*
- **DSH Web profile (CLI)**:

```powershell
dsh plugin --profile web add github:1581691211/dsh-glide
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

## Real-Time Streaming Voice & Floating Desktop Subtitles (Silent AI Captions)

Click the **microphone** button next to the **Glide** pill in the DSH composer for a Skydive-style **live subtitle** experience (AI replies stream as clean floating desktop captions without speaking aloud):
- **Live Desktop AI Subtitles (Works with Any DSH Model, Zero Extra Keys)**: Subscribes to DSH's official `agent/assistant-stream` event stream and renders streaming tokens onto a click-through, `WDA_EXCLUDEFROMCAPTURE` bottom-center `CaptionBar` so you can follow answers while staying inside Notepad, Chrome, or VS Code.
- **3 Real-Time Streaming Voice Backends**:
  - **Local Chunked Streaming (Default)**: Win32 `winmm.dll` 16 kHz capture + `faster-whisper` rolling window & energy VAD pushes live partial captions every ~0.85s as you speak (`GLIDE_WHISPER_MODEL`, optional `HF_ENDPOINT`).
  - **DashScope Paraformer Realtime (WebSocket)**: Set `DASHSCOPE_API_KEY` (optional `GLIDE_DASHSCOPE_MODEL=paraformer-realtime-v2`) for sub-300ms streaming WebSocket transcription.
  - **Gemini Live Silent-Subtitle Mode (WebSocket)**: Set `GLIDE_GEMINI_LIVE_KEY` (or `GLIDE_VOICE_ENGINE=gemini-live` + `GEMINI_API_KEY`) to connect to `BidiGenerateContent` with `responseModalities: ["TEXT"]` — streams both your live spoken transcript and Gemini's silent text reply directly to the desktop `CaptionBar`.
  - **OpenAI-Compatible HTTP Fallback**: Still supports `GLIDE_STT_URL` + `GLIDE_STT_API_KEY`.
- **Native Composer Injection & Direct Send**: Inserts finalized transcripts via `inputActions.insertText()`, or enable **Voice + Screen** / **Steer Mode** via `sessionController.prompt` with 1.5s deduplication.

## Requirements

- **OS**: Windows 10 / 11
- **Node.js**: `>= 22` (zero runtime npm dependencies)
- **Python**: `>= 3.10` with `Pillow` (`PIL`) and `tkinter` (standard Windows Python installer)

## Roadmap

- [x] **Phase 1**: Transparent Win32 click-through overlay, virtual cursor, TaskPill, Guardian two-phase confirmation + session trust window, `InputGuard` `SendInput`, DSH Cordis plugin & composer pill
- [x] **Phase 2**: Skydive-grade per-pixel alpha Win32 visual engine (minimal collaborative cursor, bilingual frosted glass TaskPill & Guardian cards) + pluggable Win32 voice capture & STT composer injection
- [x] **Phase 3 (v0.3.0–v0.3.1 Speed & Authority)**: Reusable Win32 GDI fast capture + `DisplayFrameFence`, single-HTTP `/batch` pipeline, single-writer `ActionScheduler` + `generation`/`command_id` idempotency, global double-Esc stop, physical takeover pause & local-only Guardian input verification
- [x] **Phase 4A (v0.4.0–v0.4.6 Semantic Grounding, Safety & Bilingual Polish)**: `WindowIdentity`, 64 MiB `FrameStore`, zero-dependency `ctypes` COM MTA `UIAWorker`, semantic DSL, glowing target-window border, observe-to-batch window binding & coordinate bounds guard, Guardian deadline revocation & bilingual auto-localization
- [ ] **Phase 4B (v0.5.0)**: Conditional batch (`wait_for` / `assert`), WGC window-scoped privacy shield & local OCR
- [ ] **Phase 5 (v0.6.0)**: Reusable desktop workflows (save and replay verified multi-step collaboration flows)

## License

[MIT](./LICENSE)
