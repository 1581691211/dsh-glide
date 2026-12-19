"""Reproducible local performance & cancellation-latency benchmark for DSH-Glide.

Run with:
    python scripts/bench_glide.py
    python scripts/bench_glide.py --json
"""

import argparse
import ctypes
from ctypes import wintypes
import json
import platform
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from companion.capture import _FastScreenGrabber, capture, desktop_bounds, enable_dpi_awareness
from companion.executor import InputController
from companion.hooks import PhysicalInputMonitor
from companion.layered import _bind
from companion.observation import get_window_identity
from companion.session import SessionAuthority
from companion.uia import UIAWorker


def _pct(samples, p):
    if not samples:
        return 0.0
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, max(0, round((p / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 3)


def _summary(samples):
    return {
        "n": len(samples),
        "p50_ms": _pct(samples, 50),
        "p95_ms": _pct(samples, 95),
        "min_ms": round(min(samples), 3),
        "max_ms": round(max(samples), 3),
        "mean_ms": round(statistics.fmean(samples), 3),
    }


def run_benchmark(iterations=20):
    enable_dpi_awareness()
    left, top, width, height = desktop_bounds()

    # 1. Cold & hot raw GDI capture (separate from JPEG encode)
    grabber = _FastScreenGrabber()
    t0 = time.perf_counter()
    raw_cold = grabber.grab(left, top, width, height)
    cold_raw_ms = round((time.perf_counter() - t0) * 1000, 3)

    hot_raw = []
    for _ in range(iterations):
        s = time.perf_counter()
        grabber.grab(left, top, width, height)
        hot_raw.append((time.perf_counter() - s) * 1000)

    # 2. Full capture + 1280px downscale + JPEG encode
    capture(format="jpeg", quality=82, max_dimension=1280)
    full_cap = []
    last_bytes = 0
    for _ in range(min(iterations, 10)):
        s = time.perf_counter()
        res = capture(format="jpeg", quality=82, max_dimension=1280)
        full_cap.append((time.perf_counter() - s) * 1000)
        last_bytes = len(res["data"])

    # 3. Physical hook double-Esc -> authority revocation + InputGuard release latency
    cancel_latencies = []
    release_latencies = []
    for _ in range(iterations):
        auth = SessionAuthority()
        ctrl = InputController(dry_run=True)
        ctrl.down("left")
        ctrl.guard.press("key", 0x11)
        revoked_at = {}
        released_at = {}

        def on_stop(reason):
            auth.stop(reason)
            revoked_at["t"] = time.perf_counter()
            ctrl.request_stop()
            ctrl.release_all()
            released_at["t"] = time.perf_counter()

        mon = PhysicalInputMonitor(on_takeover=lambda r: None, on_stop=on_stop)
        mon.keyboard_event(0x1B, True, now=0.0)
        mon.keyboard_event(0x1B, False, now=0.05)
        start = time.perf_counter()
        mon.keyboard_event(0x1B, True, now=0.12)
        cancel_latencies.append((revoked_at["t"] - start) * 1000)
        release_latencies.append((released_at["t"] - start) * 1000)

    # 4. Live Windows UIA benchmark against a local native fixture window (100 grounding checks)
    uia_bench = _bench_uia_fixture(iterations=max(iterations, 20), grounding_trials=100)

    return {
        "env": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "desktop_px": f"{width}x{height}",
            "raw_grab_ok": raw_cold is not None,
        },
        "gdi_raw_cold_ms": cold_raw_ms,
        "gdi_raw_hot": _summary(hot_raw),
        "capture_jpeg_1280": {**_summary(full_cap), "b64_bytes": last_bytes},
        "double_esc_to_revoke": _summary(cancel_latencies),
        "double_esc_to_release_all_dry_run": _summary(release_latencies),
        "uia_fixture": uia_bench,
    }


def _bench_uia_fixture(iterations=20, grounding_trials=100):
    import subprocess

    fixture_code = (
        "import ctypes, sys, tkinter as tk\n"
        "from ctypes import wintypes\n"
        "u = ctypes.WinDLL('user32', use_last_error=True)\n"
        "u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]\n"
        "u.GetAncestor.restype = wintypes.HWND\n"
        "u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, "
        "ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]\n"
        "u.CreateWindowExW.restype = wintypes.HWND\n"
        "root = tk.Tk()\n"
        "root.title('Glide UIA Bench')\n"
        "root.geometry('420x220+40+40')\n"
        "root.update()\n"
        "hwnd = u.GetAncestor(root.winfo_id(), 2)\n"
        "u.CreateWindowExW(0, 'BUTTON', 'Save Report', 0x50010000, 12, 12, 130, 34, hwnd, 101, None, None)\n"
        "u.CreateWindowExW(0, 'BUTTON', '保存设置', 0x50010000, 160, 12, 130, 34, hwnd, 102, None, None)\n"
        "u.CreateWindowExW(0, 'EDIT', '', 0x50810080, 12, 64, 280, 32, hwnd, 103, None, None)\n"
        "root.update()\n"
        "print(hwnd, flush=True)\n"
        "import threading\n"
        "def wait_close():\n"
        "    sys.stdin.readline()\n"
        "    root.after(0, root.destroy)\n"
        "threading.Thread(target=wait_close, daemon=True).start()\n"
        "root.mainloop()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", fixture_code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        hwnd_line = proc.stdout.readline().strip()
        if not hwnd_line:
            return {"status": "fixture_unavailable"}
        hwnd = int(hwnd_line)
        window = get_window_identity(hwnd)
        if window is None:
            return {"status": "fixture_unavailable"}
        scan_ms = []
        hits = 0
        with UIAWorker(timeout=2.0) as worker:
            first = worker.observe(window)
            if first.status != "ok":
                return {"status": first.status}
            for _ in range(iterations):
                s = time.perf_counter()
                worker.observe(window)
                scan_ms.append((time.perf_counter() - s) * 1000)
            targets = [
                {"role": "button", "name": "Save Report"},
                {"role": "button", "name": "保存设置"},
                {"role": "edit", "automation_id": "103"},
            ]
            for i in range(grounding_trials):
                sel = targets[i % len(targets)]
                res = worker.observe(window)
                matched = [e for e in res.elements if all(getattr(e, k) == v for k, v in sel.items())]
                if len(matched) == 1:
                    hits += 1
        return {
            "status": "ok",
            "scan": _summary(scan_ms),
            "grounding_trials": grounding_trials,
            "grounding_hits": hits,
            "hit_rate_pct": round(hits / grounding_trials * 100, 2),
        }
    finally:
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write("quit\n")
                proc.stdin.flush()
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    data = run_benchmark(args.iterations)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"Environment: {data['env']['platform']} | Python {data['env']['python']} | Desktop {data['env']['desktop_px']}")
    print(f"GDI raw grab (cold): {data['gdi_raw_cold_ms']} ms")
    print(f"GDI raw grab (hot):  P50={data['gdi_raw_hot']['p50_ms']} ms  P95={data['gdi_raw_hot']['p95_ms']} ms")
    print(f"Capture+JPEG 1280px: P50={data['capture_jpeg_1280']['p50_ms']} ms  P95={data['capture_jpeg_1280']['p95_ms']} ms  ({data['capture_jpeg_1280']['b64_bytes']} b64 B)")
    print(f"Double-Esc -> revoke:      P50={data['double_esc_to_revoke']['p50_ms']} ms  P95={data['double_esc_to_revoke']['p95_ms']} ms")
    print(f"Double-Esc -> release_all: P50={data['double_esc_to_release_all_dry_run']['p50_ms']} ms  P95={data['double_esc_to_release_all_dry_run']['p95_ms']} ms")
    uia = data.get("uia_fixture") or {}
    if uia.get("status") == "ok":
        print(f"UIA native fixture scan:   P50={uia['scan']['p50_ms']} ms  P95={uia['scan']['p95_ms']} ms  | Hit rate={uia['grounding_hits']}/{uia['grounding_trials']} ({uia['hit_rate_pct']}%)")
    else:
        print(f"UIA native fixture:        {uia.get('status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
