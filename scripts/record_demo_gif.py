"""Record a crisp, lightweight animated GIF demo of DSH-Glide for README / marketplace.

Zero extra dependencies beyond Pillow (uses DSH-Glide's own Win32 GDI capture).

Examples:
    # 1. Pixel-exact 8-second showcase (aligns to real open Notepad if present, shows
    #    box+label annotation, smooth virtual cursor + cyan click ripple, and Double-Esc stop):
    python scripts/record_demo_gif.py

    # 2. Record your own real DSH cross-window workflow (press Ctrl+C right after Double-Esc
    #    to stop early and save cleanly; long LLM-thinking pauses are automatically compressed):
    python scripts/record_demo_gif.py --mode live --duration 40 --countdown 4
"""

import argparse
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageChops
from companion.capture import _grab_rgb, desktop_bounds, enable_dpi_awareness
from companion.observation import activate_window, list_windows
from companion.overlay import Overlay


def _capture_frames(duration_s, fps, max_width, stop_event=None):
    interval = 1.0 / max(1, fps)
    bounds = desktop_bounds()
    frames = []
    start = time.monotonic()
    try:
        while time.monotonic() - start < duration_s:
            if stop_event is not None and stop_event.is_set():
                break
            tick = time.monotonic()
            raw = _grab_rgb(bounds, True)
            if raw.width > max_width:
                ratio = max_width / raw.width
                raw = raw.resize((max_width, max(1, round(raw.height * ratio))), Image.Resampling.LANCZOS)
            frames.append(raw)
            elapsed = time.monotonic() - tick
            sleep_s = interval - elapsed
            if sleep_s > 0:
                time.sleep(sleep_s)
    except KeyboardInterrupt:
        print("\nStopped early by Ctrl+C — encoding captured frames...", flush=True)
    return frames


def _build_shared_palette(deduped):
    """Build a 128-color palette that preserves vivid overlay accents (cyan/rose/amber)."""
    # Sample evenly across timeline + always include frames with highest color saturation.
    count = len(deduped)
    picks = set(range(0, count, max(1, count // 10)))
    picks.add(count - 1)

    def vivid_score(img):
        small = img.resize((80, 45))
        data = small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata()
        return sum(1 for r, g, b in data if (max(r, g, b) - min(r, g, b)) > 90)

    ranked = sorted(range(count), key=lambda i: vivid_score(deduped[i]), reverse=True)
    for idx in ranked[:4]:
        picks.add(idx)

    samples = [deduped[i] for i in sorted(picks)[:14]]
    sw, sh = samples[0].width, samples[0].height
    # Append a tiny swatch bar with DSH-Glide's signature accent tones so they never quantize away.
    swatch_h = 8
    sheet = Image.new("RGB", (sw, sh * len(samples) + swatch_h), (18, 22, 32))
    for idx, sample in enumerate(samples):
        sheet.paste(sample, (0, idx * sh))
    accents = [
        (0, 255, 255),    # #00ffff cyan
        (34, 211, 238),   # #22d3ee glide cyan
        (251, 113, 133),  # #fb7185 stopped rose
        (251, 191, 36),   # #fbbf24 confirm amber
        (52, 211, 153),   # #34d399 ready emerald
        (20, 24, 33),     # cursor matte ink
        (241, 245, 249),  # crisp text white
    ]
    stripe_w = max(1, sw // len(accents))
    for idx, color in enumerate(accents):
        x0 = idx * stripe_w
        sheet.paste(color, (x0, sh * len(samples), min(sw, x0 + stripe_w), sh * len(samples) + swatch_h))
    return sheet.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)


def _save_gif(frames, output_path, fps, max_pause_ms=700):
    if not frames:
        raise RuntimeError("no frames captured")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    base_ms = max(60, round(1000 / max(1, fps)))

    # Collapse identical idle frames and cap long pauses so LLM thinking stays snappy.
    deduped = [frames[0]]
    durations = [base_ms]
    for frame in frames[1:]:
        diff = ImageChops.difference(deduped[-1], frame)
        if diff.getbbox() is None:
            durations[-1] = min(max_pause_ms, durations[-1] + base_ms)
        else:
            deduped.append(frame)
            durations.append(base_ms)

    palette_img = _build_shared_palette(deduped)
    quantized = [f.quantize(palette=palette_img, dither=Image.Dither.NONE) for f in deduped]

    quantized[0].save(
        out,
        save_all=True,
        append_images=quantized[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )
    return out, len(quantized)


def _find_showcase_target():
    """Find a visible Notepad window to align annotations pixel-accurately, if open."""
    try:
        for win in list_windows(limit=30):
            proc = (win.get("process") or "").lower()
            title = (win.get("title") or "").lower()
            if "notepad" in proc or "记事本" in title:
                try:
                    activated = activate_window(hwnd=win["hwnd"]).to_dict()
                    return activated
                except Exception:
                    return win
    except Exception:
        pass
    return None


def _run_showcase(output_path, fps, max_width):
    enable_dpi_awareness()
    left, top, width, height = desktop_bounds()
    target = _find_showcase_target()
    if target and target.get("bounds_px"):
        wx, wy, ww, wh = target["bounds_px"]
        # Align cleanly to the inner editor region of the real Notepad window.
        bx, by = wx + 12, wy + 72
        bw, bh = max(240, ww - 24), max(160, wh - 110)
        label = "Notepad Editor · Pixel-Exact UIA + Overlay"
    else:
        bx, by, bw, bh = left + width // 2 - 240, top + height // 2 - 100, 480, 140
        label = "Target Region · Transparent Click-Through Overlay"

    overlay = Overlay(headless=False)
    done = threading.Event()
    frames_holder = []

    def script():
        try:
            time.sleep(0.45)
            rec_stop = threading.Event()

            def record():
                frames_holder.extend(_capture_frames(9.0, fps, max_width, stop_event=rec_stop))

            recorder = threading.Thread(target=record, daemon=True)
            recorder.start()

            overlay.set_pill("DSH-Glide · Observing", True, False)
            time.sleep(0.6)

            overlay.set_pill("DSH-Glide · Annotating", True, False)
            overlay.annotate("box", bx, by, bw, bh, color="#22d3ee")
            overlay.annotate("text", bx, max(top + 8, by - 28), text=label, color="#22d3ee")
            time.sleep(1.2)

            overlay.set_pill("DSH-Glide · Gliding & Clicking", True, False)
            overlay.move(bx + bw // 3, by + bh // 3, speed="normal")
            time.sleep(0.55)
            overlay.pulse_cursor()
            time.sleep(0.7)

            overlay.move(bx + (bw * 2) // 3, by + bh // 2, speed="fast")
            time.sleep(0.45)
            overlay.pulse_cursor()
            time.sleep(0.8)

            # Demonstrate instant safety: Double-Esc clears canvas & hides cursor.
            overlay.clear()
            overlay.hide_cursor()
            overlay.set_pill("Stopped · Double-Esc", True, True)
            time.sleep(1.5)

            rec_stop.set()
            recorder.join(timeout=5)
        finally:
            done.set()
            overlay.close()

    threading.Thread(target=script, daemon=True).start()
    overlay.run()
    done.wait(timeout=5)
    return _save_gif(frames_holder, output_path, fps)


def _run_live(output_path, duration, fps, max_width, countdown, max_pause_ms):
    enable_dpi_awareness()
    for remaining in range(countdown, 0, -1):
        print(f"Recording starts in {remaining}s...", flush=True)
        time.sleep(1)
    print(f"Recording live desktop (up to {duration:.0f}s @ {fps}fps; press Ctrl+C anytime to stop & save)...", flush=True)
    frames = _capture_frames(duration, fps, max_width)
    return _save_gif(frames, output_path, fps, max_pause_ms=max_pause_ms)


def main():
    parser = argparse.ArgumentParser(description="Record a lightweight DSH-Glide demo GIF.")
    parser.add_argument("--mode", choices=("showcase", "live"), default="showcase")
    parser.add_argument("--output", default=str(ROOT / "docs" / "assets" / "demo.gif"))
    parser.add_argument("--duration", type=float, default=40.0, help="Max duration in seconds (live mode; Ctrl+C stops early).")
    parser.add_argument("--fps", type=int, default=6, help="Capture frames per second (default: 6).")
    parser.add_argument("--max-width", type=int, default=800, help="Resize width for lightweight GitHub GIF.")
    parser.add_argument("--max-pause-ms", type=int, default=700, help="Cap identical idle pauses in ms (live mode).")
    parser.add_argument("--countdown", type=int, default=4, help="Countdown seconds before live recording.")
    args = parser.parse_args()

    if args.mode == "showcase":
        out, count = _run_showcase(args.output, args.fps, args.max_width)
    else:
        out, count = _run_live(args.output, args.duration, args.fps, args.max_width, args.countdown, args.max_pause_ms)
    size_kb = out.stat().st_size / 1024
    print(f"Saved demo GIF: {out} ({size_kb:.1f} KB, {count} frames)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
