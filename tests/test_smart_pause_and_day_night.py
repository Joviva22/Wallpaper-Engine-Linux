"""Tests for Smart Pause (games/battery/multi-screen/state) and Day/Night rotation scheduling."""
from datetime import datetime
import json
import os
import signal
import sys
import tempfile
import unittest

os.environ["HOME"] = tempfile.mkdtemp()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from wpelib import config, fullscreen_pause as fp, rotation  # noqa: E402


class SmartPauseDetectionTest(unittest.TestCase):
    def _make_proc(self, root, pid, comm, cmdline_parts):
        pdir = os.path.join(root, str(pid))
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "comm"), "w", encoding="utf-8") as f:
            f.write(comm + "\n")
        with open(os.path.join(pdir, "cmdline"), "wb") as f:
            f.write(b"\x00".join(p.encode("utf-8") for p in cmdline_parts) + b"\x00")

    def test_detect_active_games_steam_proton_custom_and_ignores_wpe(self):
        with tempfile.TemporaryDirectory() as proc:
            # Should be ignored: Wallpaper Engine itself (AppId=431960) and engine binary
            self._make_proc(proc, 100, "reaper", ["reaper", "SteamLaunch", "AppId=431960", "--", "wpe"])
            self._make_proc(proc, 101, "linux-wallpaperengine", ["linux-wallpaperengine", "--bg", "123"])
            self._make_proc(proc, 102, "steamwebhelper", ["steamwebhelper"])
            self.assertEqual(fp.detect_active_games(proc_root=proc), [])

            # Steam game (AppId=1245620)
            self._make_proc(proc, 200, "reaper", ["reaper", "SteamLaunch", "AppId=1245620", "--", "eldenring.exe"])
            # Proton / Wine game
            self._make_proc(
                proc, 201, "wine64-preloader",
                ["/path/proton/wine64-preloader", "/mnt/steamapps/common/Hades/Hades.exe"],
            )
            # Custom user process
            self._make_proc(proc, 202, "pcsx2-qt", ["/usr/bin/pcsx2-qt"])

            games = fp.detect_active_games(proc_root=proc, extra_names=["pcsx2"])
            self.assertIn("Steam AppId=1245620", games)
            self.assertIn("Hades.exe", games)
            self.assertIn("pcsx2-qt", games)

    def test_is_on_battery(self):
        with tempfile.TemporaryDirectory() as ps:
            # Desktop (no supplies)
            self.assertFalse(fp.is_on_battery(ps))

            bat = os.path.join(ps, "BAT0")
            ac = os.path.join(ps, "AC0")
            os.makedirs(bat)
            os.makedirs(ac)
            with open(os.path.join(bat, "type"), "w") as f:
                f.write("Battery\n")
            with open(os.path.join(bat, "status"), "w") as f:
                f.write("Discharging\n")
            with open(os.path.join(ac, "type"), "w") as f:
                f.write("Mains\n")
            with open(os.path.join(ac, "online"), "w") as f:
                f.write("0\n")
            self.assertTrue(fp.is_on_battery(ps))

            with open(os.path.join(ac, "online"), "w") as f:
                f.write("1\n")
            self.assertFalse(fp.is_on_battery(ps))

    def test_pauser_pauses_all_screens_for_games_and_writes_state(self):
        sent = []
        engines = {"HDMI-A-1": 10, "DP-2": 20}
        games = ["Hades.exe"]
        settings = {
            "pause_on_fullscreen": True,
            "pause_on_games": True,
            "pause_on_battery": False,
            "pause_all_screens": False,
            "game_processes": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            st_path = os.path.join(tmp, "smart_pause_state.json")
            pauser = fp.Pauser(
                kill=lambda pid, sig: sent.append((pid, sig)),
                engines_fn=lambda: dict(engines),
                stopped_fn=lambda _pid: False,
                settings_fn=lambda: dict(settings),
                games_fn=lambda extra_names=None: list(games),
                battery_fn=lambda: False,
                state_path=st_path,
            )
            orig_tree = fp.process_tree
            fp.process_tree = lambda pid, proc_root="/proc": [pid]
            try:
                pauser.apply()
                self.assertEqual(sent, [(20, signal.SIGSTOP), (10, signal.SIGSTOP)])
                with open(st_path) as fh:
                    st = json.load(fh)
                self.assertEqual(st["reason"], "game")
                self.assertEqual(st["paused_screens"], ["DP-2", "HDMI-A-1"])
                self.assertEqual(st["games"], ["Hades.exe"])

                # Game exits -> both screens resume
                games.clear()
                sent.clear()
                pauser.apply()
                self.assertEqual(sent, [(20, signal.SIGCONT), (10, signal.SIGCONT)])
                with open(st_path) as fh:
                    st = json.load(fh)
                self.assertIsNone(st["reason"])
                self.assertEqual(st["paused_screens"], [])
            finally:
                fp.process_tree = orig_tree


class DayNightRotationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = {
            n: getattr(config, n) for n in (
                "CONF_DIR", "PLAYLISTS_FILE", "PLAYLISTS_LOCK", "load_wallpapers",
                "load_hidden_ids", "load_known_bad", "web_wallpapers_allowed",
            )
        }
        config.CONF_DIR = self.tmp
        config.PLAYLISTS_FILE = os.path.join(self.tmp, "playlists.json")
        config.PLAYLISTS_LOCK = os.path.join(self.tmp, "playlists.lock")
        config.load_wallpapers = lambda: [
            {"id": "11", "type": "Scene"},
            {"id": "12", "type": "Scene"},
            {"id": "21", "type": "Scene"},
            {"id": "22", "type": "Scene"},
            {"id": "31", "type": "Scene"},
        ]
        config.load_hidden_ids = lambda: set()
        config.load_known_bad = lambda: {}
        config.web_wallpapers_allowed = lambda: True

    def tearDown(self):
        for name, val in self.saved.items():
            setattr(config, name, val)

    def _ts(self, hour):
        return datetime(2026, 12, 12, hour, 30, 0).timestamp()

    def test_active_period_and_effective_items(self):
        entry = {
            "enabled": True,
            "interval_minutes": 30,
            "items": ["31"],
            "day_night": {
                "enabled": True,
                "day_start": 7,
                "night_start": 20,
                "day_items": ["11", "12"],
                "night_items": ["21", "22"],
            },
        }
        self.assertEqual(rotation.active_period(entry, now=self._ts(10)), "day")
        self.assertEqual(rotation.effective_items(entry, now=self._ts(10)), ["11", "12"])
        self.assertEqual(rotation.active_period(entry, now=self._ts(22)), "night")
        self.assertEqual(rotation.effective_items(entry, now=self._ts(22)), ["21", "22"])
        self.assertEqual(rotation.active_period(entry, now=self._ts(3)), "night")

        # Fallback to general items when night list is empty
        entry["day_night"]["night_items"] = []
        self.assertEqual(rotation.effective_items(entry, now=self._ts(22)), ["31"])

    def test_tick_switches_immediately_on_period_change(self):
        applied = []
        t_day = self._ts(19)
        t_night = self._ts(20)  # only 1 hour later; interval is 120 min, but period changed!
        config.atomic_write_json(config.PLAYLISTS_FILE, {
            "HDMI-A-1": {
                "enabled": True,
                "interval_minutes": 120,
                "mode": "order",
                "items": ["31"],
                "current_index": 0,
                "last_switch": t_day,
                "last_period": "day",
                "day_night": {
                    "enabled": True,
                    "day_start": 7,
                    "night_start": 20,
                    "day_items": ["11", "12"],
                    "night_items": ["21", "22"],
                },
            }
        })
        rotation.tick(now=t_night, apply_fn=lambda s, w: (applied.append((s, w)), True)[1])
        self.assertEqual(applied, [("HDMI-A-1", "21")])
        st = rotation.status("HDMI-A-1", now=t_night)
        self.assertEqual(st["period"], "night")
        self.assertTrue(st["day_night_enabled"])
        self.assertEqual(st["current"], "21")


if __name__ == "__main__":
    unittest.main()
