"""Interactive desktop showcase for DSH-Glide overlay & Guardian.

Run with:
    python scripts/demo_overlay.py

Demonstrates (in dry-run mode — no real mouse/keyboard clicks are emitted):
  1. Topmost TaskPill status bar with Stop button
  2. Transparent click-through full-screen canvas annotations (boxes + labels)
  3. Smooth virtual cursor glides
  4. Guardian two-phase confirmation bar near the target point
"""

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from companion.capture import desktop_bounds
from companion.server import CompanionServer


def _run_choreography(server: CompanionServer) -> None:
    try:
        left, top, width, height = desktop_bounds()
        cx = left + width // 2
        cy = top + height // 2

        server.overlay.set_pill("Glide Demo: Observing screen...", True)
        time.sleep(0.9)

        # Phase 1: Annotate without stealing the mouse
        server.overlay.set_pill("Glide Demo: Annotating targets (click-through)", True)
        server.overlay.annotate("box", cx - 220, cy - 110, 440, 220, color="#00d4ff")
        server.overlay.annotate("text", cx - 210, cy - 144, text="DSH-Glide Transparent Canvas", color="#00d4ff")
        server.overlay.move(cx - 180, cy - 60)
        time.sleep(1.0)

        server.overlay.annotate("box", cx - 120, cy - 20, 240, 84, color="#34d399")
        server.overlay.annotate("text", cx - 112, cy - 50, text="Guardian Target Preview", color="#34d399")
        server.overlay.move(cx, cy + 20)
        time.sleep(0.8)

        # Phase 2: Guardian two-phase confirmation (dry-run — safe!)
        server.overlay.set_pill("Glide Demo: Waiting for Guardian confirmation...", True)
        result = server.action(
            "click",
            {"button": "left", "x": cx, "y": cy + 20},
            guardian="confirm",
            timeout=20,
        )
        if result.get("ok"):
            server.overlay.set_pill("Glide Demo: Approved (dry-run executed!)", True)
        else:
            decision = result.get("decision", "cancelled")
            server.overlay.set_pill(f"Glide Demo: {decision.title()} by user", True)
        time.sleep(1.8)
    finally:
        server.overlay.clear()
        server.request_shutdown()


def main() -> int:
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
