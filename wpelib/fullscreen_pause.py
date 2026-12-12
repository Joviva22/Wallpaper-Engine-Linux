"""Pausa el fondo de una pantalla mientras hay una ventana a pantalla completa, un juego
activo (Steam/Proton/gamescope/procesos configurados) o el equipo está en batería.

El motor (linux-wallpaperengine) ya pausa por pantalla completa, pero en Wayland lo
detecta con wlr-foreign-toplevel, un protocolo que KDE Plasma no implementa: en
Plasma el fondo seguia renderizando debajo de los juegos.

Aqui se hace desde fuera:
  1. Un script de KWin (API oficial de scripting, cargado por D-Bus) — o `hyprctl` si
     corre en Hyprland — avisa de qué pantallas tienen una ventana a pantalla completa,
     no minimizada y en el escritorio virtual actual.
  2. Además revisa periódicamente si hay juegos activos (`pause_on_games`) o si el
     equipo está en batería (`pause_on_battery`), leyendo la configuración en caliente.
  3. Congela (SIGSTOP) el motor y sus subprocesos (CEF en fondos web). La última imagen
     se queda fija con 0% CPU/GPU, y se reanuda (SIGCONT) al salir.

Uso: wallpaperengine-fullscreen-pause   (se queda en segundo plano; una sola instancia)
"""
import glob
import json
import os
import signal
import subprocess
import sys
import time

from wpelib import config

SERVICE = "org.wallpaperengine.FullscreenPause"
OBJECT_PATH = "/"
KWIN_PLUGIN = "wallpaperengine-fullscreen-pause"
RECHECK_SECONDS = 3

DEFAULT_SMART_PAUSE = {
    "pause_on_fullscreen": True,
    "pause_on_games": True,
    "pause_on_battery": False,
    "pause_all_screens": False,
    "game_processes": [],
}

_GAME_MARKERS = ("gamescope", "gamemoderun")
_WINE_LOADERS = ("wine-preloader", "wine64-preloader", "wineserver")
_IGNORE_COMM = {
    "linux-wallpaperengine",
    "wallpaperengine-picker",
    "wallpaperengine-tray",
    "wallpaperengine-fullscreen-pause",
    "steam",
    "steamwebhelper",
}

INTROSPECTION_XML = f"""
<node>
  <interface name="{SERVICE}">
    <method name="SetFullscreenOutputs">
      <arg type="s" name="outputs" direction="in"/>
    </method>
  </interface>
</node>
"""

KWIN_SCRIPT = f"""// Generado por wallpaperengine-picker: avisa de las pantallas con ventanas a pantalla completa.
const SERVICE = "{SERVICE}";

function onCurrentDesktop(w) {{
    if (w.onAllDesktops) return true;
    const current = workspace.currentDesktop;
    return w.desktops.some(d => d.id === current.id);
}}

function report() {{
    const outputs = {{}};
    for (const w of workspace.windowList()) {{
        if (!w.fullScreen || w.minimized || !w.normalWindow) continue;
        if (!onCurrentDesktop(w) || !w.output) continue;
        outputs[w.output.name] = true;
    }}
    callDBus(SERVICE, "/", SERVICE, "SetFullscreenOutputs", Object.keys(outputs).join(","));
}}

function watch(w) {{
    w.fullScreenChanged.connect(report);
    w.minimizedChanged.connect(report);
    w.outputChanged.connect(report);
    w.desktopsChanged.connect(report);
}}

workspace.windowList().forEach(watch);
workspace.windowAdded.connect(w => {{ watch(w); report(); }});
workspace.windowRemoved.connect(report);
workspace.currentDesktopChanged.connect(report);
report();
"""


def parse_outputs(text):
    """'eDP-1,HDMI-A-1' -> {'eDP-1', 'HDMI-A-1'}"""
    return {part.strip() for part in (text or "").split(",") if part.strip()}


def engine_pids(conf_dir=None):
    """{pantalla: pid} de los motores en marcha, a partir de pid_PANTALLA.pid."""
    base = conf_dir or config.CONF_DIR
    found = {}
    for path in glob.glob(os.path.join(base, "pid_*.pid")):
        screen = os.path.basename(path)[len("pid_"):-len(".pid")]
        try:
            with open(path) as f:
                pid = int(f.read().strip())
        except (OSError, ValueError):
            continue
        if _is_engine(pid):
            found[screen] = pid
    return found


def _is_engine(pid, proc_root="/proc"):
    try:
        with open(f"{proc_root}/{pid}/cmdline", "rb") as f:
            return b"linux-wallpaperengine" in f.read()
    except OSError:
        return False


def process_tree(pid, proc_root="/proc"):
    """El pid y todos sus descendientes (CEF lanza subprocesos para los fondos web)."""
    children = {}
    for entry in os.listdir(proc_root):
        if not entry.isdigit():
            continue
        try:
            with open(f"{proc_root}/{entry}/stat") as f:
                stat = f.read()
        except OSError:
            continue
        # El nombre puede tener espacios y parentesis: el ppid va despues del ultimo ')'.
        fields = stat[stat.rfind(")") + 2:].split()
        if len(fields) >= 2 and fields[1].isdigit():
            children.setdefault(int(fields[1]), []).append(int(entry))
    tree, pending = [], [pid]
    while pending:
        current = pending.pop()
        tree.append(current)
        pending.extend(children.get(current, []))
    return tree


def is_stopped(pid, proc_root="/proc"):
    try:
        with open(f"{proc_root}/{pid}/stat") as f:
            stat = f.read()
    except OSError:
        return False
    return stat[stat.rfind(")") + 2:].split()[0] in ("T", "t")


def plan_signals(engines, fullscreen_outputs, stopped):
    """Lista de (pid_motor, senal) para que solo esten congeladas las pantallas a pantalla completa."""
    actions = []
    for screen, pid in sorted(engines.items()):
        want_stopped = screen in fullscreen_outputs
        if want_stopped and pid not in stopped:
            actions.append((pid, signal.SIGSTOP))
        elif not want_stopped and pid in stopped:
            actions.append((pid, signal.SIGCONT))
    return actions


def send_to_tree(pid, sig, kill=os.kill):
    # Al congelar, primero el padre (deja de pedir trabajo a los hijos); al reanudar,
    # primero los hijos (el padre los encuentra ya listos).
    tree = process_tree(pid)
    order = tree if sig == signal.SIGSTOP else list(reversed(tree))
    for p in order:
        try:
            kill(p, sig)
        except (ProcessLookupError, PermissionError):
            pass


def state_file(conf_dir=None):
    return os.path.join(conf_dir or config.CONF_DIR, "smart_pause_state.json")


def load_smart_pause_settings():
    cfg = config.load_json(config.CONFIG_FILE, {})
    if not isinstance(cfg, dict):
        cfg = {}
    out = dict(DEFAULT_SMART_PAUSE)
    for key in ("pause_on_fullscreen", "pause_on_games", "pause_on_battery", "pause_all_screens"):
        if key in cfg and isinstance(cfg[key], bool):
            out[key] = cfg[key]
    procs = cfg.get("game_processes")
    if isinstance(procs, list):
        out["game_processes"] = [str(p).strip() for p in procs if str(p).strip()]
    return out


def save_smart_pause_settings(updates):
    with config.FileLock(os.path.join(config.CONF_DIR, "config.lock")):
        cfg = config.load_config()
        for key in ("pause_on_fullscreen", "pause_on_games", "pause_on_battery", "pause_all_screens"):
            if key in updates:
                cfg[key] = bool(updates[key])
        if "game_processes" in updates and isinstance(updates["game_processes"], list):
            cfg["game_processes"] = [str(p).strip() for p in updates["game_processes"] if str(p).strip()]
        config.save_config(cfg)
        config.CONFIG.update(cfg)
    return load_smart_pause_settings()


def load_smart_pause_state(conf_dir=None):
    data = config.load_json(state_file(conf_dir), {})
    return data if isinstance(data, dict) else {}


def detect_active_games(proc_root="/proc", extra_names=None):
    """Detecta juegos activos en /proc (Steam/Proton, gamescope, gamemoderun o lista personalizada)."""
    extra = [n.strip().lower() for n in (extra_names or []) if str(n).strip()]
    found = []
    seen = set()
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        pdir = os.path.join(proc_root, entry)
        try:
            with open(os.path.join(pdir, "comm"), encoding="utf-8", errors="replace") as f:
                comm = f.read().strip()
        except OSError:
            continue
        comm_l = comm.lower()
        if comm_l in _IGNORE_COMM:
            continue
        try:
            with open(os.path.join(pdir, "cmdline"), "rb") as f:
                raw_cmd = f.read()
        except OSError:
            continue
        if not raw_cmd:
            continue
        parts = [p.decode("utf-8", errors="replace") for p in raw_cmd.split(b"\x00") if p]
        cmd = " ".join(parts)
        cmd_l = cmd.lower()

        matched = None
        if "steamlaunch" in cmd_l and "appid=" in cmd_l:
            # Ignorar Wallpaper Engine (AppId=431960)
            if f"appid={config.APPID}" not in cmd_l:
                for token in parts:
                    if token.lower().startswith("appid="):
                        matched = f"Steam {token}"
                        break
                if not matched:
                    matched = "Steam"
        elif comm_l in _GAME_MARKERS:
            matched = comm
        elif comm_l in _WINE_LOADERS and ("steamapps/common" in cmd_l or "proton" in cmd_l):
            if "wallpaper_engine" not in cmd_l and "wallpaper32" not in cmd_l and "wallpaper64" not in cmd_l:
                exe = next((os.path.basename(t) for t in parts if t.lower().endswith(".exe")), comm)
                matched = exe
        elif extra:
            for name in extra:
                if name in comm_l or name in cmd_l:
                    matched = comm or name
                    break

        if matched and matched not in seen:
            seen.add(matched)
            found.append(matched)
    return sorted(found)


def is_on_battery(power_root="/sys/class/power_supply"):
    """True si el equipo tiene una batería descargándose y ningún adaptador de corriente conectado."""
    try:
        supplies = os.listdir(power_root)
    except OSError:
        return False
    discharging = False
    for name in supplies:
        base = os.path.join(power_root, name)
        try:
            with open(os.path.join(base, "type"), encoding="utf-8", errors="replace") as f:
                kind = f.read().strip().lower()
        except OSError:
            continue
        if kind == "mains":
            try:
                with open(os.path.join(base, "online"), encoding="utf-8", errors="replace") as f:
                    if f.read().strip() == "1":
                        return False
            except OSError:
                pass
        elif kind == "battery":
            try:
                with open(os.path.join(base, "status"), encoding="utf-8", errors="replace") as f:
                    if f.read().strip().lower() == "discharging":
                        discharging = True
            except OSError:
                pass
    return discharging


def detect_hyprland_fullscreen_outputs(run_fn=subprocess.run):
    """Consulta hyprctl en sesiones Hyprland; devuelve set[str] o None si no aplica."""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return None
    try:
        mon_res = run_fn(["hyprctl", "monitors", "-j"], capture_output=True, text=True, timeout=2)
        cli_res = run_fn(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=2)
        if mon_res.returncode != 0 or cli_res.returncode != 0:
            return None
        monitors = json.loads(mon_res.stdout or "[]")
        clients = json.loads(cli_res.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    active_ws = {}
    id_to_name = {}
    for m in monitors:
        if not isinstance(m, dict):
            continue
        mid = m.get("id")
        name = m.get("name")
        if mid is not None and name:
            id_to_name[mid] = name
            ws = m.get("activeWorkspace") or {}
            if isinstance(ws, dict) and ws.get("id") is not None:
                active_ws[name] = ws["id"]
    out = set()
    for c in clients:
        if not isinstance(c, dict) or not c.get("fullscreen") or c.get("hidden"):
            continue
        name = id_to_name.get(c.get("monitor"))
        ws = c.get("workspace") or {}
        if name and isinstance(ws, dict) and ws.get("id") == active_ws.get(name):
            out.add(name)
    return out


def ensure_daemon_running():
    """Arranca wallpaperengine-fullscreen-pause en segundo plano si no hay una instancia activa."""
    bin_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
        "bin",
        "wallpaperengine-fullscreen-pause",
    )
    if not os.path.isfile(bin_path):
        return False
    try:
        subprocess.Popen(
            [bin_path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False


class Pauser:
    def __init__(
        self,
        kill=os.kill,
        engines_fn=engine_pids,
        stopped_fn=is_stopped,
        settings_fn=None,
        games_fn=None,
        battery_fn=None,
        state_path=None,
    ):
        self.fullscreen = set()
        self.paused = set()  # pids que hemos congelado nosotros
        self._kill = kill
        self._engines = engines_fn
        self._is_stopped = stopped_fn
        self._settings_fn = settings_fn
        self._games_fn = games_fn
        self._battery_fn = battery_fn
        self._state_path = state_path
        self._last_state = None
        self.last_reason = None
        self.last_games = []

    def set_fullscreen(self, outputs):
        self.fullscreen = set(outputs)
        self.apply()

    def _effective_targets(self, engines):
        settings = self._settings_fn() if self._settings_fn else {
            "pause_on_fullscreen": True,
            "pause_on_games": False,
            "pause_on_battery": False,
            "pause_all_screens": False,
            "game_processes": [],
        }
        all_screens = set(engines.keys())
        self.last_games = []
        if settings.get("pause_on_games") and self._games_fn is not None:
            games = self._games_fn(extra_names=settings.get("game_processes"))
            if games:
                self.last_games = list(games)
                self.last_reason = "game"
                return all_screens
        if settings.get("pause_on_battery") and self._battery_fn is not None:
            if self._battery_fn():
                self.last_reason = "battery"
                return all_screens
        if settings.get("pause_on_fullscreen", True) and self.fullscreen:
            self.last_reason = "fullscreen"
            return all_screens if settings.get("pause_all_screens") else set(self.fullscreen)
        self.last_reason = None
        return set()

    def _write_state(self, engines, targets):
        if not self._state_path:
            return
        paused_screens = sorted(s for s in targets if s in engines)
        payload = {
            "paused_screens": paused_screens,
            "reason": self.last_reason if paused_screens else None,
            "games": self.last_games[:3] if self.last_reason == "game" else [],
        }
        if payload == self._last_state:
            return
        self._last_state = payload
        try:
            config.atomic_write_json(self._state_path, {**payload, "updated_at": int(time.time())})
        except OSError:
            pass

    def apply(self):
        engines = self._engines()
        targets = self._effective_targets(engines)
        stopped = {pid for pid in engines.values() if pid in self.paused or self._is_stopped(pid)}
        for pid, sig in plan_signals(engines, targets, stopped):
            send_to_tree(pid, sig, kill=self._kill)
            if sig == signal.SIGSTOP:
                self.paused.add(pid)
            else:
                self.paused.discard(pid)
        self.paused &= set(engines.values())
        self._write_state(engines, targets)
        return True

    def resume_all(self):
        for pid in list(self.paused):
            send_to_tree(pid, signal.SIGCONT, kill=self._kill)
        self.paused.clear()
        self.last_reason = None
        self.last_games = []
        self._write_state({}, set())


def _script_path():
    return os.path.join(config.CONF_DIR, "kwin-fullscreen-pause.js")


def _load_kwin_script(bus, Gio, GLib):
    path = _script_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(KWIN_SCRIPT)
    proxy = Gio.DBusProxy.new_sync(
        bus, Gio.DBusProxyFlags.NONE, None, "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", None
    )
    # Recargar siempre: asi el script nuevo informa del estado actual al arrancar.
    proxy.call_sync("unloadScript", GLib.Variant("(s)", (KWIN_PLUGIN,)), Gio.DBusCallFlags.NONE, -1, None)
    proxy.call_sync("loadScript", GLib.Variant("(ss)", (path, KWIN_PLUGIN)), Gio.DBusCallFlags.NONE, -1, None)
    proxy.call_sync("start", None, Gio.DBusCallFlags.NONE, -1, None)
    return proxy


def main():
    settings = load_smart_pause_settings()
    if not any((
        settings.get("pause_on_fullscreen"),
        settings.get("pause_on_games"),
        settings.get("pause_on_battery"),
    )):
        print("Todas las opciones de pausa inteligente están desactivadas en config.json")
        return 0

    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    loop = GLib.MainLoop()
    pauser = Pauser(
        settings_fn=load_smart_pause_settings,
        games_fn=detect_active_games,
        battery_fn=is_on_battery,
        state_path=state_file(),
    )
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)

    def on_call(_conn, _sender, _path, _iface, method, params, invocation):
        if method == "SetFullscreenOutputs":
            pauser.set_fullscreen(parse_outputs(params.unpack()[0]))
        invocation.return_value(None)

    bus.register_object(OBJECT_PATH, node.interfaces[0], on_call, None, None)
    owner = {"ok": None, "hyprland_poll": False}

    def acquired(*_a):
        owner["ok"] = True
        try:
            owner["kwin"] = _load_kwin_script(bus, Gio, GLib)
        except GLib.Error as exc:
            # Si no estamos en KWin, seguimos activos para pausa por juegos/batería y/o Hyprland.
            owner["hyprland_poll"] = bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))
            print(f"KWin no disponible ({exc.message}); continuando en modo juegos/batería.", file=sys.stderr)

    def lost(*_a):
        if owner["ok"] is None:
            print("Ya hay otra instancia en marcha.")
        loop.quit()

    name_id = Gio.bus_own_name_on_connection(
        bus, SERVICE, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, acquired, lost
    )

    def periodic_check():
        if owner.get("hyprland_poll"):
            fs = detect_hyprland_fullscreen_outputs()
            if fs is not None:
                pauser.fullscreen = fs
        return pauser.apply()

    # Los motores se reinician (cambio de fondo, crash): revisar cada pocos segundos.
    GLib.timeout_add_seconds(RECHECK_SECONDS, periodic_check)

    def stop(*_a):
        loop.quit()
        return GLib.SOURCE_REMOVE

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, sig, stop)
    try:
        loop.run()
    finally:
        pauser.resume_all()  # nunca dejar un fondo congelado al salir
        if "kwin" in owner:
            try:
                owner["kwin"].call_sync(
                    "unloadScript", GLib.Variant("(s)", (KWIN_PLUGIN,)), Gio.DBusCallFlags.NONE, -1, None
                )
            except GLib.Error:
                pass
        Gio.bus_unown_name(name_id)
    return 0
