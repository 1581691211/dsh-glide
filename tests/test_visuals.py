"""Unit tests for the Skydive-inspired per-pixel alpha visual renderer."""

import tempfile
import unittest
from pathlib import Path
from PIL import Image

from companion.overlay import Guardian, Overlay
from companion.server import CompanionServer
from companion.visuals import (
    render_box_annotation,
    render_cursor,
    render_guardian,
    render_pill,
    render_preview_sheet,
    render_text_annotation,
    render_window_border_edges,
)


def _has_alpha_variance(image: Image.Image) -> bool:
    assert image.mode == "RGBA"
    alpha = image.getchannel("A").tobytes()
    return min(alpha) == 0 and max(alpha) > 200 and any(0 < a < 255 for a in alpha)


class VisualRendererTests(unittest.TestCase):
    def test_cursor_renders_per_pixel_alpha_and_pulse(self):
        idle, hotspot = render_cursor(pulse=0.0)
        pulsing, hotspot2 = render_cursor(pulse=0.45, accent="#f59e0b")
        self.assertEqual(idle.size, (112, 96))
        self.assertEqual(hotspot, hotspot2)
        self.assertTrue(_has_alpha_variance(idle))
        self.assertTrue(_has_alpha_variance(pulsing))
        self.assertNotEqual(idle.tobytes(), pulsing.tobytes())

    def test_pill_renders_all_tones_cjk_and_stop_hit_rect(self):
        for tone, text in (
            ("working", "Working · 正在观察"),
            ("confirm", "Awaiting confirmation"),
            ("ready", "Ready"),
            ("stopped", "Stopped"),
        ):
            with self.subTest(tone=tone):
                img, hits = render_pill(text, tone=tone, phase=0.3, hover_stop=False)
                img_hover, _ = render_pill(text, tone=tone, phase=0.3, hover_stop=True)
                self.assertTrue(_has_alpha_variance(img))
                self.assertIn("stop", hits)
                x0, y0, x1, y1 = hits["stop"]
                self.assertTrue(0 <= x0 < x1 <= img.width)
                self.assertTrue(0 <= y0 < y1 <= img.height)
                self.assertNotEqual(img.tobytes(), img_hover.tobytes())

    def test_guardian_card_renders_summary_countdown_and_hit_rects(self):
        img_full, hits = render_guardian("Click left (580, 292)", progress=1.0, hover=None)
        img_low, _ = render_guardian("Click left (580, 292)", progress=0.25, hover="confirm")
        self.assertTrue(_has_alpha_variance(img_full))
        for key in ("confirm", "cancel"):
            self.assertIn(key, hits)
            x0, y0, x1, y1 = hits[key]
            self.assertTrue(0 <= x0 < x1 <= img_full.width)
            self.assertTrue(0 <= y0 < y1 <= img_full.height)
        self.assertNotEqual(img_full.tobytes(), img_low.tobytes())

    def test_annotations_and_clip_render_clean_rgba(self):
        box = render_box_annotation(240, 120, "#22d3ee")
        clipped = render_box_annotation(8000, 8000, "#22d3ee", clip=(0, 0, 200, 140))
        label = render_text_annotation("目标区域 · Target", "#22d3ee")
        self.assertTrue(_has_alpha_variance(box))
        self.assertEqual(clipped.size, (200, 140))
        self.assertTrue(_has_alpha_variance(label))

    def test_window_border_edges_render_four_lightweight_strips(self):
        edges = render_window_border_edges(900, 600, color="#facc15", thickness=10)
        self.assertEqual(edges["thickness"], 10)
        self.assertEqual(edges["top"].size, (900, 10))
        self.assertEqual(edges["bottom"].size, (900, 10))
        self.assertEqual(edges["left"].size, (10, 580))
        self.assertEqual(edges["right"].size, (10, 580))
        # Outer rim is solid bright yellow; inner edge fades smoothly.
        self.assertGreater(edges["top"].getpixel((450, 0))[3], 220)
        self.assertLess(edges["top"].getpixel((450, 9))[3], 40)
        self.assertGreater(edges["top"].getpixel((0, 9))[3], 220)

    def test_overlay_target_window_sets_and_clears_on_stop(self):
        server = CompanionServer(host="127.0.0.1", port=0, headless=True, dry_run=True)
        try:
            server.overlay.set_target_window((100, 120, 800, 500))
            self.assertEqual(server.overlay.target_window,
                             {"x": 100, "y": 120, "width": 800, "height": 500, "color": "#facc15"})
            server.stop_actions("double_esc")
            self.assertIsNone(server.overlay.target_window)
        finally:
            server.server_close()

    def test_preview_sheet_exports_valid_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "qa.png"
            render_preview_sheet(out)
            self.assertTrue(out.exists())
            with Image.open(out) as sheet:
                self.assertGreater(sheet.width, 600)
                self.assertGreater(sheet.height, 400)


class GuardianSummaryForwardingTests(unittest.TestCase):
    def test_server_passes_readable_summary_into_guardian(self):
        server = CompanionServer(host="127.0.0.1", port=0, headless=True, dry_run=True)
        captured = {}
        try:
            def fake_check(x, y, timeout=30, summary=None):
                captured["args"] = (x, y, timeout, summary)
                return "cancelled"
            server.guardian.check = fake_check
            result = server.action("click", {"button": "left", "x": 580, "y": 292}, guardian="confirm")
            self.assertEqual(result, {"ok": False, "decision": "cancelled"})
            self.assertEqual(captured["args"][0:2], (580, 292))
            self.assertIn("Click", str(captured["args"][3]))
            self.assertIn("580", str(captured["args"][3]))
        finally:
            server.server_close()

    def test_headless_guardian_stores_summary_on_confirmation(self):
        overlay = Overlay(headless=True)
        guardian = Guardian(overlay=overlay)
        req_id = guardian.begin(100, 200, summary="Move (100, 200)")
        self.assertEqual(overlay.confirmation["summary"], "Move (100, 200)")
        guardian.cancel()
        self.assertEqual(guardian.wait(req_id, timeout=1), "cancelled")


if __name__ == "__main__":
    unittest.main()
