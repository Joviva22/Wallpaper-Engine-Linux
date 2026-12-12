"""Tests for background library health check & auto-repair (`wpelib/health_check.py`)."""
import os
import sys
import tempfile
import unittest

from PIL import Image

os.environ["HOME"] = tempfile.mkdtemp()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from wpelib import compat, config, health_check as hc  # noqa: E402


class HealthCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = {
            n: getattr(config, n) for n in ("CONF_DIR", "KNOWN_BAD_FILE")
        }
        config.CONF_DIR = self.tmp
        config.KNOWN_BAD_FILE = os.path.join(self.tmp, "known_bad.json")

    def tearDown(self):
        for name, val in self.saved.items():
            setattr(config, name, val)

    def test_analyze_screenshot_detects_black_uniform_and_valid(self):
        black = os.path.join(self.tmp, "black.png")
        Image.new("RGB", (64, 36), (0, 0, 0)).save(black)
        ok, mean, std, reason = hc.analyze_screenshot(black)
        self.assertFalse(ok)
        self.assertIn("negra", reason.lower())

        grey = os.path.join(self.tmp, "grey.png")
        Image.new("RGB", (64, 36), (178, 178, 178)).save(grey)
        ok, _, _, reason = hc.analyze_screenshot(grey)
        self.assertFalse(ok)
        self.assertIn("uniforme", reason.lower())

        good = os.path.join(self.tmp, "good.png")
        img = Image.new("RGB", (64, 36), (20, 40, 120))
        for x in range(32, 64):
            for y in range(36):
                img.putpixel((x, y), (220, 180, 90))
        img.save(good)
        ok, mean, std, reason = hc.analyze_screenshot(good)
        self.assertTrue(ok)
        self.assertGreater(std, 10.0)
        self.assertEqual(reason, "")

    def test_detect_shader_error_ignores_benign_lines(self):
        benign = (
            "Failed to initialize GLEW: No GLX display\n"
            "GLFW error 65548: Wayland\n"
            "Cannot resolve texture _rt_FullDepthBuffer for fragment shader\n"
        )
        self.assertEqual(hc.detect_shader_error(benign), "")
        fatal = benign + "Failed to compile fragment shader chromatic_aberration.frag\n"
        self.assertIn("Failed to compile", hc.detect_shader_error(fatal))

    def test_check_wallpaper_auto_repairs_and_clears_known_bad(self):
        config.atomic_write_json(config.KNOWN_BAD_FILE, {"111": {"returncode": 1, "detail": "old crash"}})
        calls = {"n": 0}

        def fake_probe(_wid):
            calls["n"] += 1
            if calls["n"] == 1:
                return False, "Pantalla negra detectada", 0.0, 0.0, 0
            return True, "", 95.0, 42.0, 0

        res = hc.check_wallpaper(
            "111",
            item={"id": "111", "title": "Test Scene", "type": "Scene"},
            auto_repair=True,
            web_allowed=False,
            probe_fn=fake_probe,
            repair_fn=lambda _w: (True, "Corregido padding vectorial"),
        )
        self.assertEqual(res.state, compat.OK)
        self.assertTrue(res.repaired)
        self.assertNotIn("111", config.load_known_bad())
        hist = compat.load_history()
        self.assertEqual(hist["111"]["state"], compat.OK)
        self.assertEqual(hist["111"]["source"], "check_repaired")

    def test_check_wallpaper_blocks_web_when_disabled(self):
        res = hc.check_wallpaper(
            "222",
            item={"id": "222", "title": "Web App", "type": "Web"},
            web_allowed=False,
            probe_fn=lambda _w: self.fail("should not launch engine for disabled web"),
        )
        self.assertEqual(res.state, compat.BLOCKED)

    def test_select_targets_and_runner_cancellation(self):
        items = [
            {"id": "1", "title": "Old OK", "mtime": 10},
            {"id": "2", "title": "New Untested", "mtime": 50},
            {"id": "3", "title": "Broken", "mtime": 30},
            {"id": "4", "title": "Hidden", "mtime": 60},
            {"id": "5", "title": "Preset", "mtime": 70, "preset": True},
        ]
        known_bad = {"3": {"returncode": 1}}
        history = {"1": {"state": compat.OK}}
        hidden = {"4"}

        untested = hc.select_targets(items, "untested", known_bad, history, hidden)
        self.assertEqual([i["id"] for i in untested], ["2"])

        failed = hc.select_targets(items, "failed", known_bad, history, hidden)
        self.assertEqual([i["id"] for i in failed], ["3"])

        all_t = hc.select_targets(items, "all", known_bad, history, hidden)
        self.assertEqual([i["id"] for i in all_t], ["2", "3", "1"])

        seen = []
        done_flag = {}

        def fake_check(wid, **_kw):
            seen.append(wid)
            if len(seen) == 1:
                runner.cancel()
            return hc.CheckResult(wid=wid, title=wid, state=compat.OK)

        runner = hc.HealthCheckRunner(
            all_t,
            on_done=lambda rs, c: done_flag.update(count=len(rs), cancelled=c),
            check_fn=fake_check,
        )
        runner.start()
        runner.join(timeout=5)
        self.assertEqual(seen, ["2"])
        self.assertEqual(done_flag, {"count": 1, "cancelled": True})


if __name__ == "__main__":
    unittest.main()
