"""Interactive desktop showcase for DSH-Glide overlay & Guardian.

Run with:
    python scripts/demo_overlay.py

Demonstrates (in dry-run mode — no real mouse/keyboard clicks are emitted):
  1. Frosted glass TaskPill with animated emblem and Stop button
  2. Per-pixel-alpha click-through annotations (boxes + CJK labels)
  3. Smooth luminous virtual cursor glides and confirmation pulse
  4. Guardian confirmation card with action summary and countdown

Click a card's body to focus its keyboard controls (Enter/Escape).
Use --preview to export the static light/dark QA sheet instead.
"""

import argparse
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from companion.capture import desktop_bounds
from companion.server import CompanionServer
from companion.visuals import render_preview_sheet


def _run_choreography(server: CompanionServer) -> None:
    try:
        left, top, width, height = desktop_bounds()
        cx = left + width // 2
        cy = top + height // 2

        server.overlay.set_pill("Working · 正在观察", True, False)
        time.sleep(0.9)

        # Phase 1: Annotate without stealing the mouse
        server.overlay.set_pill("Working · 标注目标", True, False)
        server.overlay.annotate("box", cx - 220, cy - 110, 440, 220, color="#00d4ff")
        server.overlay.annotate("text", cx - 210, cy - 144, text="DSH Glide · 目标区域", color="#00d4ff")
        server.overlay.move(cx - 180, cy - 60)
        time.sleep(1.0)

        server.overlay.annotate("box", cx - 120, cy - 20, 240, 84, color="#34d399")
        server.overlay.annotate("text", cx - 112, cy - 50, text="Guardian Target Preview", color="#34d399")
        server.overlay.move(cx, cy + 20)
        time.sleep(0.8)

        # Phase 2: Guardian two-phase confirmation (dry-run — safe!)
        server.overlay.set_pill("Awaiting confirmation", True, False)
        result = server.action(
            "click",
            {"button": "left", "x": cx, "y": cy + 20},
            guardian="confirm",
            timeout=20,
        )
        if result.get("ok"):
            server.overlay.set_pill("Ready · Approved", True, True)
        else:
            decision = result.get("decision", "cancelled")
            server.overlay.set_pill(f"{decision.title()} by user", True, True)
        time.sleep(1.8)
    finally:
        server.overlay.clear()
        server.request_shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", nargs="?", const="preview_qa.png", metavar="PNG")
    args = parser.parse_args()
    if args.preview:
        render_preview_sheet(args.preview)
        print(f"Saved {args.preview}")
        return 0
    server = CompanionServer(host="127.0.0.1", port=0, headless=False, dry_run=True)
    http_thread = threading.Thread(target=server.serve_forever, name="demo-http", daemon=True)
    demo_thread = threading.Thread(target=_run_choreography, args=(server,), name="demo-flow", daemon=True)
    with server:
        http_thread.start()
        demo_thread.start()
        try:
            server.overlay.run()
        finally:
            server.request_shutdown()
            http_thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
