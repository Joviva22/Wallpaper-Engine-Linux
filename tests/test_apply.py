import os
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

os.environ["HOME"] = tempfile.mkdtemp()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from wpelib import compat, apply, config  # noqa: E402


def wait_for(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def kill_pidfiles(conf_dir):
    """Termina los motores falsos que hayan quedado vivos (sin pkill -f, que podria
    alcanzar procesos ajenos)."""
    for name in os.listdir(conf_dir):
        if name.startswith("pid_") and name.endswith(".pid"):
            pid = apply._read_pid(os.path.join(conf_dir, name))
            if pid and apply._is_engine(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass


class Base(unittest.TestCase):
    """Aisla config en un directorio temporal y pone un 'linux-wallpaperengine' falso."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = {"PATCHED_ENGINE_DIR": config.PATCHED_ENGINE_DIR}
        config.PATCHED_ENGINE_DIR = os.path.join(self.tmp, "patched-engine")
        self._engine_executable = config.engine_executable
        config.engine_executable = lambda: "linux-wallpaperengine"
        old = config.CONF_DIR
        new = os.path.join(self.tmp, "conf")
        os.makedirs(new)
        for name in dir(config):
            val = getattr(config, name)
            if name.endswith("_FILE") and isinstance(val, str) and val.startswith(old):
                self.saved[name] = val
                setattr(config, name, new + val[len(old):])
        for name, val in (("CONF_DIR", new), ("WORKSHOP_DIR", os.path.join(self.tmp, "ws")),
                          ("ASSETS_DIR", os.path.join(self.tmp, "assets"))):
            self.saved[name] = getattr(config, name)
            setattr(config, name, val)
        os.makedirs(os.path.join(config.WORKSHOP_DIR, "123"))
        os.makedirs(os.path.join(config.WORKSHOP_DIR, "456"))

        self.bindir = os.path.join(self.tmp, "bin")
        os.makedirs(self.bindir)
        self.engine_log = os.path.join(self.tmp, "engine_args.log")
        self.write_engine("sleep 30")
        self._path = os.environ["PATH"]
        os.environ["PATH"] = self.bindir + os.pathsep + self._path
        config._SPEED_SUPPORTED = None

    def tearDown(self):
        config.engine_executable = self._engine_executable
        os.environ["PATH"] = self._path
        for name, val in self.saved.items():
            setattr(config, name, val)
        config._SPEED_SUPPORTED = None
        kill_pidfiles(config.CONF_DIR)

    def write_engine(self, body):
        path = os.path.join(self.bindir, "linux-wallpaperengine")
        with open(path, "w") as f:
            f.write(f'#!/bin/sh\nif [ "$1" = "--help" ]; then echo "Usage: x [--speed VAR]"; exit 0; fi\n'
                    f'echo "$@" >> {self.engine_log}\n{body}\n')
        os.chmod(path, 0o755)

    def known_bad(self):
        return config.load_known_bad()


class ArgsTest(Base):
    def test_defaults(self):
        cmd = apply.engine_command("eDP-1", "123")
        self.assertEqual(cmd[0], "linux-wallpaperengine")
        self.assertIn("--silent", cmd)
        self.assertNotIn("--volume", cmd)
        self.assertEqual(cmd[cmd.index("--scaling") + 1], "fill")
        self.assertEqual(cmd[cmd.index("--bg") + 1], os.path.join(config.WORKSHOP_DIR, "123"))
        self.assertNotIn("--speed", cmd)

    def test_audio_scaling_props_speed(self):
        config.save_audio({"eDP-1": {"muted": False, "volume": 70}})
        config.save_scaling({"eDP-1": "fit", "HDMI-A-1": "bogus"})
        config.save_properties({"123": {"a": "x y", "b": True, "c": 1.5, "d": 3}})
        config.save_speed({"eDP-1": 2.0})
        cmd = apply.engine_command("eDP-1", "123")
        self.assertEqual(cmd[cmd.index("--volume") + 1], "70")
        self.assertNotIn("--silent", cmd)
        self.assertEqual(cmd[cmd.index("--scaling") + 1], "fit")
        props = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--set-property"]
        self.assertEqual(props, ["a=x y", "b=true", "c=1.5", "d=3"])
        self.assertEqual(cmd[cmd.index("--speed") + 1], "2.0")
        self.assertEqual(apply.scaling_for("HDMI-A-1"), "fill")

    def test_speed_omitted_without_engine_support(self):
        config.save_speed({"eDP-1": 2.0})
        config._SPEED_SUPPORTED = False
        self.assertNotIn("--speed", apply.engine_command("eDP-1", "123"))

    def test_unmuted_false_is_not_collapsed(self):
        config.save_audio({"a": {"muted": False}, "b": {}})
        self.assertEqual(apply.audio_args("a"), ["--volume", "50"])
        self.assertEqual(apply.audio_args("b"), ["--silent"])


class PresetTest(Base):
    def test_preset_loads_parent_with_overrides(self):
        for wid, data in (("456", {"type": "scene"}),
                          ("123", {"dependency": "456", "preset": {"rate": 100, "skip": None}})):
            config.atomic_write_json(os.path.join(config.WORKSHOP_DIR, wid, "project.json"), data)
        cmd = apply.engine_command("eDP-1", "123")
        self.assertEqual(cmd[cmd.index("--bg") + 1], os.path.join(config.WORKSHOP_DIR, "456"))
        self.assertIn("rate=100", cmd)
        self.assertFalse(any(a.startswith("skip=") for a in cmd))


class EngineEnvTest(Base):
    def make_project(self, wid, kind):
        os.makedirs(os.path.join(config.WORKSHOP_DIR, wid), exist_ok=True)
        config.atomic_write_json(os.path.join(config.WORKSHOP_DIR, wid, "project.json"),
                                 {"title": "t", "type": kind})

    def test_web_gets_ld_preload_scene_does_not(self):
        libdir = os.path.join(self.tmp, "opt")
        os.makedirs(libdir)
        open(os.path.join(libdir, "libcef.so"), "w").close()
        with open(os.path.join(self.bindir, "linux-wallpaperengine"), "w") as f:
            f.write(f"#!/bin/bash\ncd {libdir}; exec true\n")
        os.chmod(os.path.join(self.bindir, "linux-wallpaperengine"), 0o755)
        self.make_project("123", "Web")
        self.make_project("456", "scene")
        self.assertEqual(apply.engine_env("123").get("LD_PRELOAD"), os.path.join(libdir, "libcef.so"))
        self.assertNotIn("LD_PRELOAD", apply.engine_env("456"))
        self.assertEqual(apply.project_type("999"), "")

    def test_web_without_libcef_is_left_alone(self):
        self.make_project("123", "web")
        old = apply.find_libcef
        apply.find_libcef = lambda: None
        try:
            self.assertNotIn("LD_PRELOAD", apply.engine_env("123"))
        finally:
            apply.find_libcef = old


class ParseTest(Base):
    def test_valid(self):
        pairs, err = apply.parse_pairs(["eDP-1=123", "HDMI-A-1=456"])
        self.assertIsNone(err)
        self.assertEqual(pairs, [("eDP-1", "123"), ("HDMI-A-1", "456")])

    def test_invalid(self):
        for bad in ("nope", "=123", "eDP-1=", "eDP-1=../x", "a b=123", "eDP-1=999"):
            pairs, err = apply.parse_pairs([bad])
            self.assertIsNone(pairs, bad)
            self.assertTrue(err, bad)


class CrashClassificationTest(unittest.TestCase):
    def test_returncodes(self):
        self.assertTrue(apply.returncode_is_crash(-signal.SIGSEGV))
        self.assertTrue(apply.returncode_is_crash(139))
        self.assertTrue(apply.returncode_is_crash(-signal.SIGABRT))
        self.assertFalse(apply.returncode_is_crash(-signal.SIGTERM))
        self.assertFalse(apply.returncode_is_crash(143))
        self.assertFalse(apply.returncode_is_crash(0))
        self.assertTrue(apply.returncode_is_crash(1))

    def test_log_pattern_only_after_offset(self):
        path = os.path.join(tempfile.mkdtemp(), "l.log")
        with open(path, "w") as f:
            f.write("Segmentation fault\n")
        size = os.path.getsize(path)
        self.assertTrue(apply.log_has_crash(path, 0))
        self.assertFalse(apply.log_has_crash(path, size))
        with open(path, "a") as f:
            f.write("terminate called after throwing\n")
        self.assertTrue(apply.log_has_crash(path, size))


class WatcherTest(Base):
    def test_segfault_is_recorded_then_cleared(self):
        self.write_engine("ulimit -c 0; kill -SEGV $$")
        apply.restart_screen("eDP-1", "123")
        self.assertIn("123", self.known_bad())
        self.assertEqual(self.known_bad()["123"]["screen"], "eDP-1")
        self.write_engine("exit 0")
        apply.restart_screen("eDP-1", "123")
        self.assertNotIn("123", self.known_bad())

    def test_log_pattern_crash(self):
        self.write_engine('echo "terminate called after throwing" >&2; exit 1')
        apply.restart_screen("eDP-1", "456")
        self.assertIn("456", self.known_bad())

    def test_replacement_is_not_a_crash(self):
        t = threading.Thread(target=apply.restart_screen, args=("eDP-1", "123"))
        t.start()
        self.assertTrue(wait_for(lambda: apply._read_pid(apply.pid_file("eDP-1"))))
        first = apply._read_pid(apply.pid_file("eDP-1"))
        # Segundo apply para la misma pantalla mientras el primero esta vivo.
        t2 = threading.Thread(target=apply.restart_screen, args=("eDP-1", "456"))
        t2.start()
        self.assertTrue(wait_for(lambda: apply._read_pid(apply.pid_file("eDP-1")) not in (None, first)))
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertFalse(apply._alive(first))
        self.assertEqual(self.known_bad(), {})
        second = apply._read_pid(apply.pid_file("eDP-1"))
        os.kill(second, signal.SIGTERM)
        t2.join(5)

    def test_stale_pid_of_other_process_is_not_killed(self):
        other = subprocess.Popen(["sleep", "30"])
        try:
            with open(apply.pid_file("eDP-1"), "w") as f:
                f.write(str(other.pid))
            self.write_engine("exit 0")
            apply.restart_screen("eDP-1", "123")
            self.assertIsNone(other.poll())
        finally:
            other.kill()
            other.wait()

    def test_log_rotation(self):
        with open(apply.log_file("eDP-1"), "wb") as f:
            f.write(b"x" * (apply.MAX_LOG_BYTES + 1))
        self.write_engine("exit 0")
        apply.restart_screen("eDP-1", "123")
        self.assertTrue(os.path.isfile(apply.log_file("eDP-1") + ".1"))
        self.assertLess(os.path.getsize(apply.log_file("eDP-1")), 1024)


class AutoRepairTest(Base):
    def setUp(self):
        super().setUp()
        from wpelib import repair
        self.repair = repair
        self._ws = repair.WORKSHOP_DIR
        repair.WORKSHOP_DIR = config.WORKSHOP_DIR
        import json
        from tests.test_repair import build_pkg
        scene = {"objects": [{"text": {}, "padding": "8.0 8.0"}]}
        self.pkg = os.path.join(config.WORKSHOP_DIR, "123", "scene.pkg")
        build_pkg(self.pkg, {"scene.json": json.dumps(scene).encode()})
        # Motor falso: crashea con la firma del bug hasta que el .pkg esta reparado.
        self.write_engine(
            f'if [ ! -f "{self.pkg}.bak_original" ]; then '
            'echo "what():  [json.exception.type_error.302] type must be number, but is string" >&2; '
            'ulimit -c 0; kill -ABRT $$; fi\nsleep 30')

    def tearDown(self):
        self.repair.WORKSHOP_DIR = self._ws
        super().tearDown()

    def test_crash_is_repaired_and_relaunched(self):
        t = threading.Thread(target=apply.restart_screen, args=("eDP-1", "123"))
        t.start()
        self.assertTrue(wait_for(lambda: os.path.isfile(self.pkg + ".bak_original")))
        self.assertTrue(wait_for(lambda: (lambda p: p and apply._is_engine(p) and apply._alive(p))(
            apply._read_pid(apply.pid_file("eDP-1")))))
        self.assertEqual(self.known_bad(), {})
        with open(apply.log_file("eDP-1")) as f:
            self.assertIn("auto-reparacion", f.read())
        pid = apply._read_pid(apply.pid_file("eDP-1"))
        os.kill(pid, signal.SIGTERM)
        t.join(10)
        self.assertFalse(t.is_alive())

    def test_unrepairable_crash_is_recorded_without_loop(self):
        self.write_engine('echo "type_error.302" >&2; ulimit -c 0; kill -ABRT $$')
        os.remove(self.pkg)  # nada que reparar
        apply.restart_screen("eDP-1", "123")
        self.assertIn("123", self.known_bad())


class RollbackTest(Base):
    CRASH_456 = 'case "$*" in *"/456"*) ulimit -c 0; kill -SEGV $$;; esac\nsleep 30'

    def setUp(self):
        super().setUp()
        self._stable = apply.STABLE_SECONDS
        apply.STABLE_SECONDS = 0.3
        self.write_engine(self.CRASH_456)

    def tearDown(self):
        apply.STABLE_SECONDS = self._stable
        super().tearDown()

    def start(self, screen, wid):
        t = threading.Thread(target=apply.restart_screen, args=(screen, wid), daemon=True)
        t.start()
        return t

    def status(self, screen="eDP-1"):
        return config.load_json(os.path.join(config.CONF_DIR, f"status_{screen}.json"), {})

    def test_failed_new_wallpaper_restores_the_last_good_one(self):
        self.start("eDP-1", "123")
        self.assertTrue(wait_for(lambda: apply.get_last_good("eDP-1") == "123"))
        first_pid = apply._read_pid(apply.pid_file("eDP-1"))
        self.start("eDP-1", "456")
        self.assertTrue(wait_for(lambda: self.status().get("state") == "rolled_back"))
        status = self.status()
        self.assertEqual((status["id"], status["failed_id"]), ("123", "456"))
        self.assertTrue(status["detail"])
        self.assertIn("456", self.known_bad())
        self.assertEqual(config.load_json(config.CURRENT_FILE, {}).get("eDP-1"), "123")
        pid = apply._read_pid(apply.pid_file("eDP-1"))
        self.assertTrue(apply._alive(pid))
        self.assertNotEqual(pid, first_pid)
        self.assertEqual(apply.get_last_good("eDP-1"), "123")
        history = compat.load_history()
        self.assertEqual((history["123"]["state"], history["456"]["state"]), ("ok", "failed"))

    def test_without_a_previous_good_wallpaper_nothing_is_restored(self):
        t = self.start("eDP-1", "456")
        t.join(10)
        self.assertEqual(self.status()["state"], "failed")
        self.assertIsNone(apply.get_last_good("eDP-1"))
        self.assertFalse(apply._alive(apply._read_pid(apply.pid_file("eDP-1")) or 0))

    def test_unstable_wallpaper_is_not_remembered(self):
        apply.STABLE_SECONDS = 30
        self.write_engine("exit 0")
        self.start("eDP-1", "123").join(10)
        self.assertIsNone(apply.get_last_good("eDP-1"))

    def test_no_rollback_loop_when_the_restored_one_also_fails(self):
        apply.mark_last_good("eDP-1", "123")
        self.write_engine("ulimit -c 0; kill -SEGV $$")
        t = self.start("eDP-1", "456")
        t.join(20)
        self.assertFalse(t.is_alive())
        self.assertEqual(sorted(self.known_bad()), ["123", "456"])

    def test_rollback_to_a_removed_wallpaper_is_skipped(self):
        apply.mark_last_good("eDP-1", "999")  # la carpeta no existe
        t = self.start("eDP-1", "456")
        t.join(10)
        self.assertEqual(self.status()["state"], "failed")


class EndToEndTest(unittest.TestCase):
    def test_script_detaches_and_records(self):
        home = tempfile.mkdtemp()
        ws = os.path.join(home, ".local/share/Steam/steamapps/workshop/content/431960/123")
        os.makedirs(ws)
        bindir = os.path.join(home, "bin")
        os.makedirs(bindir)
        eng = os.path.join(bindir, "linux-wallpaperengine")
        with open(eng, "w") as f:
            f.write('#!/bin/sh\nif [ "$1" = "--help" ]; then exit 0; fi\nexec sleep 30\n')
        os.chmod(eng, 0o755)
        env = dict(os.environ, HOME=home, PATH=bindir + os.pathsep + os.environ["PATH"])
        script = os.path.join(ROOT, "bin", "wallpaperengine-apply")
        out = subprocess.run([script, "eDP-1=123"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        conf = os.path.join(home, ".config/wallpaperengine-picker")
        pidfile = os.path.join(conf, "pid_eDP-1.pid")
        try:
            self.assertTrue(wait_for(lambda: apply._read_pid(pidfile)))
            pid = apply._read_pid(pidfile)
            self.assertTrue(apply._alive(pid))
            self.assertEqual(config.load_json(os.path.join(conf, "current.json"), {}), {"eDP-1": "123"})
            bad = subprocess.run([script, "eDP-1=../x"], env=env, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
        finally:
            kill_pidfiles(conf)


class PreRepairTest(Base):
    def test_pre_repair_fixes_broken_project_before_launch(self):
        import json
        from unittest import mock
        from wpelib import repair
        wid = "777"
        folder = os.path.join(config.WORKSHOP_DIR, wid)
        os.makedirs(folder, exist_ok=True)
        proj = os.path.join(folder, "project.json")
        with open(proj, "w", encoding="utf-8") as f:
            json.dump({
                "type": "scene",
                "file": "scene.json",
                "general": {"properties": {"mode": {"type": "combo", "options": [{"label": "A", "value": 1}], "index": 0}}},
            }, f)
        with mock.patch.object(repair, "WORKSHOP_DIR", config.WORKSHOP_DIR):
            self.assertTrue(apply.pre_repair_if_needed(wid, apply.log_file("eDP-1")))
            self.assertTrue(os.path.isfile(proj + ".bak_original"))
            self.assertFalse(apply.pre_repair_if_needed(wid, apply.log_file("eDP-1")))
        fixed = config.load_json(proj, {})
        self.assertEqual(fixed["general"]["properties"]["mode"]["value"], "1")


if __name__ == "__main__":
    unittest.main()
