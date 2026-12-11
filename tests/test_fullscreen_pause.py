import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

os.environ["HOME"] = tempfile.mkdtemp()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from wpelib import fullscreen_pause as fp  # noqa: E402


class PlanTest(unittest.TestCase):
    def test_parse_outputs(self):
        self.assertEqual(fp.parse_outputs("eDP-1, HDMI-A-1,,"), {"eDP-1", "HDMI-A-1"})
        self.assertEqual(fp.parse_outputs(""), set())

    def test_only_fullscreen_screens_are_stopped(self):
        engines = {"eDP-1": 10, "HDMI-A-1": 20}
        self.assertEqual(fp.plan_signals(engines, {"HDMI-A-1"}, set()), [(20, signal.SIGSTOP)])
        self.assertEqual(fp.plan_signals(engines, set(), {20}), [(20, signal.SIGCONT)])
        self.assertEqual(fp.plan_signals(engines, {"HDMI-A-1"}, {20}), [])

    def test_pauser_tracks_restarted_engines_and_resumes_on_exit(self):
        sent = []
        engines = {"eDP-1": 10}
        pauser = fp.Pauser(
            kill=lambda pid, sig: sent.append((pid, sig)),
            engines_fn=lambda: dict(engines),
            stopped_fn=lambda _pid: False,
        )
        original_tree = fp.process_tree
        fp.process_tree = lambda pid, proc_root="/proc": [pid]
        try:
            pauser.set_fullscreen({"eDP-1"})
            self.assertEqual(sent, [(10, signal.SIGSTOP)])
            engines["eDP-1"] = 11  # the watcher restarted the engine (new wallpaper)
            pauser.apply()
            self.assertEqual(sent[-1], (11, signal.SIGSTOP))
            self.assertEqual(pauser.paused, {11})
            pauser.resume_all()
            self.assertEqual(sent[-1], (11, signal.SIGCONT))
            self.assertEqual(pauser.paused, set())
        finally:
            fp.process_tree = original_tree

    def test_kwin_script_reports_through_dbus(self):
        self.assertIn('callDBus(SERVICE, "/", SERVICE, "SetFullscreenOutputs"', fp.KWIN_SCRIPT)
        self.assertIn("w.fullScreen", fp.KWIN_SCRIPT)
        self.assertIn("w.minimized", fp.KWIN_SCRIPT)


class RealProcessTest(unittest.TestCase):
    """Congela y reanuda un proceso de verdad con un hijo (como CEF en los fondos web)."""

    def test_stop_and_continue_whole_tree(self):
        proc = subprocess.Popen(
            ["sh", "-c", "sleep 30 & wait"], start_new_session=True,
        )
        try:
            deadline = time.time() + 5
            tree = [proc.pid]
            while time.time() < deadline and len(tree) < 2:
                tree = fp.process_tree(proc.pid)
                time.sleep(0.05)
            self.assertGreaterEqual(len(tree), 2)
            fp.send_to_tree(proc.pid, signal.SIGSTOP)
            time.sleep(0.2)
            self.assertTrue(all(fp.is_stopped(p) for p in tree))
            fp.send_to_tree(proc.pid, signal.SIGCONT)
            time.sleep(0.2)
            self.assertFalse(any(fp.is_stopped(p) for p in tree))
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    def test_engine_pids_ignores_foreign_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "pid_eDP-1.pid"), "w") as f:
                f.write(str(os.getpid()))  # a python process, not the engine
            with open(os.path.join(tmp, "pid_HDMI-A-1.pid"), "w") as f:
                f.write("")
            self.assertEqual(fp.engine_pids(tmp), {})


if __name__ == "__main__":
    unittest.main()
