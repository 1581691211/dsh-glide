"""Environment self-check (`python -m companion.doctor`) for DSH-Glide."""

import importlib.util
import json
import os
import platform
import sys

from .capture import desktop_bounds, enable_dpi_awareness


def _is_windows_store_stub(executable):
    low = (executable or "").replace("/", "\\").lower()
    return "\\microsoft\\windowsapps\\" in low


def run_doctor():
    checks = []
    issues = []

    def add_check(check_id, ok, detail, severity="error", fix=None):
        entry = {"id": check_id, "ok": bool(ok), "detail": detail}
        if not ok:
            entry["severity"] = severity
            if fix:
                entry["fix"] = fix
            issues.append({
                "id": check_id,
                "severity": severity,
                "message": detail,
                **({"fix": fix} if fix else {}),
            })
        checks.append(entry)

    # 1. Operating system
    is_win = sys.platform == "win32"
    add_check(
        "platform",
        is_win,
        f"{platform.system()} {platform.release()}" if is_win else f"Unsupported OS: {sys.platform} (Windows 10/11 required)",
        severity="error",
        fix=None if is_win else "DSH-Glide currently requires Windows 10 or 11.",
    )

    # 2. Python version & Store stub check
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 10) and not _is_windows_store_stub(sys.executable)
    if _is_windows_store_stub(sys.executable):
        py_detail = f"Windows Store Python stub detected ({sys.executable})"
        py_fix = "Install standard Python 3.10+ from https://www.python.org/downloads/ (check 'Add python.exe to PATH')."
    elif sys.version_info < (3, 10):
        py_detail = f"Python {py_ver} is too old (3.10+ required)"
        py_fix = "Upgrade to Python 3.10+ from https://www.python.org/downloads/."
    else:
        py_detail = f"Python {py_ver} ({sys.executable})"
        py_fix = None
    add_check("python", py_ok, py_detail, severity="error", fix=py_fix)

    # 3. Pillow (required for capture & per-pixel alpha visuals)
    try:
        import PIL
        from PIL import Image  # noqa: F401
        add_check("pillow", True, f"Pillow {getattr(PIL, '__version__', 'installed')}")
    except Exception as exc:
        add_check(
            "pillow",
            False,
            f"Pillow missing ({exc})",
            severity="error",
            fix=f'"{sys.executable}" -m pip install Pillow',
        )

    # 4. tkinter (required for overlay event loop)
    try:
        import tkinter  # noqa: F401
        add_check("tkinter", True, "tkinter available")
    except Exception as exc:
        add_check(
            "tkinter",
            False,
            f"tkinter unavailable ({exc})",
            severity="error",
            fix="Reinstall Python from python.org with the 'tcl/tk and IDLE' option checked.",
        )

    # 5. DPI awareness & virtual desktop bounds
    display = None
    if is_win:
        try:
            enable_dpi_awareness()
            left, top, width, height = desktop_bounds()
            display = {"left": left, "top": top, "width": width, "height": height}
            add_check("display", width > 0 and height > 0, f"DPI-aware virtual desktop {width}x{height} at ({left},{top})")
        except Exception as exc:
            add_check("display", False, f"Desktop bounds check failed ({exc})", severity="warning")

    # 6. Windows UIA COM availability (best-effort)
    if is_win:
        try:
            import ctypes
            ctypes.WinDLL("ole32")
            ctypes.WinDLL("uiautomationcore")
            add_check("uia", True, "Windows UIAutomationCore.dll available")
        except Exception as exc:
            add_check(
                "uia",
                False,
                f"UIAutomationCore unavailable ({exc}); will fall back to vision + auto grid",
                severity="warning",
            )

    # 7. Optional experimental voice STT
    stt_url = os.environ.get("GLIDE_STT_URL", "").strip()
    has_whisper = importlib.util.find_spec("faster_whisper") is not None
    if stt_url:
        add_check("voice_stt", True, f"Experimental voice STT configured via HTTP ({stt_url})", severity="info")
    elif has_whisper:
        add_check("voice_stt", True, "Experimental voice STT: faster-whisper installed (local model downloads on first use)", severity="info")
    else:
        add_check(
            "voice_stt",
            True,
            "Experimental voice STT optional: install faster-whisper or set GLIDE_STT_URL to enable",
            severity="info",
        )

    blocking = [item for item in issues if item.get("severity") == "error"]
    return {
        "ok": len(blocking) == 0,
        "platform": sys.platform,
        "python": {"version": py_ver, "executable": sys.executable},
        "display": display,
        "checks": checks,
        "issues": issues,
    }


def main():
    report = run_doctor()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
