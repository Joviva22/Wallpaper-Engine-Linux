"""Pausa el fondo de una pantalla mientras hay una ventana a pantalla completa en ella.

El motor (linux-wallpaperengine) ya pausa por pantalla completa, pero en Wayland lo
detecta con wlr-foreign-toplevel, un protocolo que KDE Plasma no implementa: en
Plasma el fondo seguia renderizando debajo de los juegos.

Aqui se hace desde fuera:
  1. Un script de KWin (API oficial de scripting, cargado por D-Bus) mira las ventanas
     y avisa por D-Bus de que pantallas tienen una ventana a pantalla completa, no
     minimizada y en el escritorio virtual actual.
  2. Este demonio recibe el aviso y congela (SIGSTOP) el motor de esas pantallas y sus
     subprocesos (los fondos web usan procesos de CEF). La ultima imagen se queda fija,
     sin gastar CPU ni GPU. Al salir de pantalla completa se reanuda (SIGCONT).

Uso: wallpaperengine-fullscreen-pause   (se queda en segundo plano; una sola instancia)
Se desactiva con "pause_on_fullscreen": false en config.json.
"""
import glob
import os
import signal
import sys

from wpelib import config

SERVICE = "org.wallpaperengine.FullscreenPause"
OBJECT_PATH = "/"
KWIN_PLUGIN = "wallpaperengine-fullscreen-pause"
RECHECK_SECONDS = 3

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


class Pauser:
    def __init__(self, kill=os.kill, engines_fn=engine_pids, stopped_fn=is_stopped):
        self.fullscreen = set()
        self.paused = set()  # pids que hemos congelado nosotros
        self._kill = kill
        self._engines = engines_fn
        self._is_stopped = stopped_fn

    def set_fullscreen(self, outputs):
        self.fullscreen = set(outputs)
        self.apply()

    def apply(self):
        engines = self._engines()
        stopped = {pid for pid in engines.values() if pid in self.paused or self._is_stopped(pid)}
        for pid, sig in plan_signals(engines, self.fullscreen, stopped):
            send_to_tree(pid, sig, kill=self._kill)
            if sig == signal.SIGSTOP:
                self.paused.add(pid)
            else:
                self.paused.discard(pid)
        self.paused &= set(engines.values())
        return True

    def resume_all(self):
        for pid in list(self.paused):
            send_to_tree(pid, signal.SIGCONT, kill=self._kill)
        self.paused.clear()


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
    cfg = config.load_json(config.CONFIG_FILE, {})
    if isinstance(cfg, dict) and cfg.get("pause_on_fullscreen") is False:
        print("Pausa por pantalla completa desactivada en config.json")
        return 0

    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    loop = GLib.MainLoop()
    pauser = Pauser()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)

    def on_call(_conn, _sender, _path, _iface, method, params, invocation):
        if method == "SetFullscreenOutputs":
            pauser.set_fullscreen(parse_outputs(params.unpack()[0]))
        invocation.return_value(None)

    bus.register_object(OBJECT_PATH, node.interfaces[0], on_call, None, None)
    owner = {"ok": None}

    def acquired(*_a):
        owner["ok"] = True
        try:
            owner["kwin"] = _load_kwin_script(bus, Gio, GLib)
        except GLib.Error as exc:
            print(f"No se pudo cargar el script de KWin: {exc.message}", file=sys.stderr)
            loop.quit()

    def lost(*_a):
        if owner["ok"] is None:
            print("Ya hay otra instancia en marcha.")
        loop.quit()

    name_id = Gio.bus_own_name_on_connection(
        bus, SERVICE, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, acquired, lost
    )
    # Los motores se reinician (cambio de fondo, crash): revisar cada pocos segundos.
    GLib.timeout_add_seconds(RECHECK_SECONDS, pauser.apply)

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
