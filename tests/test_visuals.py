"""Unit tests for the Skydive-inspired per-pixel alpha visual renderer."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from PIL import Image

from companion.overlay import Guardian, Overlay
from companion.server import CompanionServer
from companion.visuals import (
    localize_action_summary,
    localize_pill_text,
    render_box_annotation,
    render_caption,
    render_caption_choices,
    render_cursor,
    render_guardian,
    render_pill,
    render_preview_sheet,
    render_text_annotation,
    render_window_border_edges,
    resolve_locale,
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


class OverlayLocalizationTests(unittest.TestCase):
    def test_resolve_locale_explicit_and_env_override(self):
        self.assertEqual(resolve_locale("zh"), "zh")
        self.assertEqual(resolve_locale("zh-CN"), "zh")
        self.assertEqual(resolve_locale("en-US"), "en")
        with mock.patch.dict(os.environ, {"GLIDE_LANG": "zh-Hans"}, clear=False):
            self.assertEqual(resolve_locale(), "zh")
        with mock.patch.dict(os.environ, {"GLIDE_LANG": "en"}, clear=False):
            self.assertEqual(resolve_locale(), "en")

    def test_localize_pill_text_zh_and_en(self):
        self.assertEqual(localize_pill_text("Working", "zh"), "执行中")
        self.assertEqual(localize_pill_text("Working · 正在观察", "zh"), "执行中 · 正在观察")
        self.assertEqual(localize_pill_text("Stopped · Double-Esc", "zh"), "已急停 · 双击 Esc")
        self.assertEqual(localize_pill_text("Paused · Takeover", "zh"), "已暂停 · 用户接管")
        self.assertEqual(localize_pill_text("Listening...", "zh"), "正在聆听…")
        self.assertEqual(localize_pill_text("Transcribing...", "zh"), "正在转写…")
        self.assertEqual(localize_pill_text("Ready", "zh"), "就绪")
        self.assertEqual(localize_pill_text("自定义提示", "zh"), "自定义提示")
        self.assertEqual(localize_pill_text("Stopped · Double-Esc", "en"), "Stopped · Double-Esc")

    def test_localize_action_summary_zh_and_en(self):
        self.assertEqual(localize_action_summary("Allow action?", "zh"), "允许执行此操作？")
        self.assertEqual(localize_action_summary("Move (100, 200)", "zh"), "移动光标 (100, 200)")
        self.assertEqual(localize_action_summary("Click left (580, 292)", "zh"), "点击左键 (580, 292)")
        self.assertEqual(localize_action_summary("Double click right (10, 20)", "zh"), "双击右键 (10, 20)")
        self.assertEqual(localize_action_summary("Scroll vertical -360 (400, 300)", "zh"), "纵向滚动 -360 (400, 300)")
        self.assertEqual(localize_action_summary("Hotkey CTRL+S", "zh"), "快捷键 CTRL+S")
        self.assertEqual(localize_action_summary("Paste text (5 chars): hello", "zh"), "粘贴文本（5 字）：hello")
        self.assertEqual(localize_action_summary("Selection copy", "zh"), "选区操作：复制")
        self.assertEqual(localize_action_summary("Invoke Submit (580, 292)", "zh"), "触发控件 Submit (580, 292)")
        self.assertEqual(localize_action_summary("Click left (580, 292)", "en"), "Click left (580, 292)")

    def test_pill_and_guardian_render_distinct_zh_and_en_frames(self):
        pill_zh, hits_zh = render_pill("Working", tone="working", phase=0.2, locale="zh")
        pill_en, hits_en = render_pill("Working", tone="working", phase=0.2, locale="en")
        self.assertNotEqual(pill_zh.tobytes(), pill_en.tobytes())
        self.assertIn("stop", hits_zh)
        self.assertIn("stop", hits_en)

        card_zh, ghits_zh = render_guardian("Click left (580, 292)", progress=0.7, locale="zh")
        card_en, ghits_en = render_guardian("Click left (580, 292)", progress=0.7, locale="en")
        self.assertNotEqual(card_zh.tobytes(), card_en.tobytes())
        self.assertEqual(set(ghits_zh.keys()), {"confirm", "cancel"})
        self.assertEqual(set(ghits_en.keys()), {"confirm", "cancel"})

    def test_overlay_set_pill_records_locale_without_mutating_canonical_text(self):
        overlay = Overlay(headless=True)
        with mock.patch.dict(os.environ, {"GLIDE_LANG": "", "GLIDE_LOCALE": ""}, clear=False):
            overlay.set_pill("Working", True, False, locale="zh-CN")
            self.assertEqual(overlay.pill, {"text": "Working", "visible": True})
            self.assertEqual(overlay.locale, "zh")
        # Explicit GLIDE_LANG env var overrides automatic DSH client locale sync.
        with mock.patch.dict(os.environ, {"GLIDE_LANG": "en"}, clear=False):
            overlay.set_pill("Working", True, False, locale="zh-CN")
            self.assertEqual(overlay.locale, "en")
        with self.assertRaises(ValueError):
            overlay.set_pill("Working", locale=123)

    def test_caption_renders_user_and_assistant_bilingual_and_clears_on_stop(self):
        img_user = render_caption("正在打开记事本并粘贴内容", speaker="user", partial=True, locale="zh")
        img_ai = render_caption("Done! Pasted the summary into Notepad cleanly.", speaker="assistant", partial=False, locale="en")
        img_long = render_caption("这是一段非常长的实时流式字幕文本，" * 12, speaker="assistant", partial=True, locale="zh")
        self.assertTrue(_has_alpha_variance(img_user))
        self.assertTrue(_has_alpha_variance(img_ai))
        self.assertTrue(_has_alpha_variance(img_long))
        self.assertGreater(img_long.height, img_user.height)

        server = CompanionServer(host="127.0.0.1", port=0, headless=True, dry_run=True)
        try:
            server.overlay.set_caption(text="AI 正在思考", speaker="assistant", visible=True, partial=True)
            self.assertTrue(server.overlay.caption["visible"])
            self.assertEqual(server.overlay.caption["text"], "AI 正在思考")
            server.stop_actions("double_esc")
            self.assertFalse(server.overlay.caption["visible"])
            self.assertEqual(server.overlay.caption["text"], "")
        finally:
            server.server_close()

    def test_caption_choices_card_and_choice_manager_selection_and_stop(self):
        from concurrent.futures import ThreadPoolExecutor
        import time

        img, hits = render_caption_choices(
            "要把内容保存到哪里？", ["保存到桌面", "覆盖原文件", "取消"], progress=0.8, hover="opt:0", locale="zh"
        )
        self.assertTrue(_has_alpha_variance(img))
        for key in ("opt:0", "opt:1", "opt:2", "cancel"):
            self.assertIn(key, hits)

        server = CompanionServer(host="127.0.0.1", port=0, headless=True, dry_run=True)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(server.choices.ask, "保存到哪里？", ["桌面", "文档"], 10)
                deadline = time.monotonic() + 2
                while not server.choices.pending and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertTrue(server.choices.pending)
                self.assertTrue(server.choices.respond(1))
                res = pending.result(timeout=3)
            self.assertEqual(res, {"ok": True, "decision": "selected", "index": 1, "choice": "文档"})

            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(server.choices.ask, "继续？", ["是", "否"], 10)
                deadline = time.monotonic() + 2
                while not server.choices.pending and time.monotonic() < deadline:
                    time.sleep(0.005)
                server.stop_actions("double_esc")
                res2 = pending.result(timeout=3)
            self.assertEqual(res2, {"ok": False, "decision": "stopped"})
        finally:
            server.server_close()

    def test_caption_bar_and_choice_prompt_match_real_layered_window_signature(self):
        import inspect
        from companion.layered import LayeredWindow
        from companion.overlay import CaptionBar, ChoicePrompt

        present_sig = inspect.signature(LayeredWindow.present)
        calls = []

        class StrictFakeWindow:
            last_kwargs = {}

            def __init__(self, *args, **kwargs):
                StrictFakeWindow.last_kwargs = dict(kwargs)
                self.visible = False

            def present(self, *args, **kwargs):
                present_sig.bind(self, *args, **kwargs)
                calls.append(("present", args[1], args[2]))
                self.visible = True

            def raise_top(self):
                calls.append(("raise_top",))

            def hover(self):
                return None

            def hide(self):
                self.visible = False

            def destroy(self):
                self.visible = False

        class FakeRoot:
            def winfo_screenwidth(self):
                return 1920

            def winfo_screenheight(self):
                return 1080

            def after(self, ms, fn):
                return 1

            def after_cancel(self, token):
                pass

        with mock.patch("companion.overlay.LayeredWindow", StrictFakeWindow):
            bar = CaptionBar(FakeRoot(), desktop=object())
            bar.update("正在聆听，请说话…", speaker="user", visible=True, partial=True, locale="zh")
            self.assertTrue(any(c[0] == "present" for c in calls))
            self.assertTrue(any(c[0] == "raise_top" for c in calls))
            bar.destroy()

            calls.clear()
            prompt = ChoicePrompt(FakeRoot(), desktop=object(), question="保存到哪里？",
                                  options=["桌面", "文档"], progress=lambda: 0.8,
                                  on_select=lambda idx: None, locale="zh")
            self.assertTrue(StrictFakeWindow.last_kwargs.get("require_local_input"))
            self.assertTrue(any(c[0] == "present" for c in calls))
            self.assertTrue(any(c[0] == "raise_top" for c in calls))
            prompt.destroy()

    def test_v0412_forged_ask_respond_is_rejected_without_test_approval(self):
        import threading
        from test_companion import request

        server = CompanionServer(host="127.0.0.1", port=0, headless=True, dry_run=True, allow_test_approval=False)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Production default allow_test_approval=False rejects forged HTTP /ask/respond.
            status, body = request(server.port, "/ask/respond", {"index": 0}, server.token)
            self.assertEqual(status, 403)
            self.assertIn("local input", body["error"])
        finally:
            server.request_shutdown()
            thread.join(timeout=5)
            server.server_close()


if __name__ == "__main__":
    unittest.main()
