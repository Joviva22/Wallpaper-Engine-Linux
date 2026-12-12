"""Comprobación y auto-reparación en segundo plano de fondos de la biblioteca.

Lanza cada fondo en una ventana pequeña aislada con `--screenshot`, analiza si el
renderizado real tiene contenido (detectando pantalla negra, imagen uniforme o
errores fatales de shader/motor), intenta auto-reparar con `repair.attempt_repair`
si falla, y actualiza `compat.json` y `known_bad.json` para que las tarjetas
muestren su estado real en la galería.
"""
from dataclasses import dataclass
from datetime import datetime
import os
import subprocess
import tempfile
import threading
import time

from PIL import Image, ImageStat

from . import compat, config, repair


FATAL_LOG_MARKERS = (
    "failed to compile",
    "failed to link",
    "shader compile failed",
    "segmentation fault",
    "terminate called",
    "std::exception",
    "unhandled exception",
    "abort",
)

BENIGN_LOG_MARKERS = (
    "failed to initialize glew",
    "glfw error",
    "fullscreen detection not supported",
    "_rt_fulldepthbuffer",
)


@dataclass
class CheckResult:
    wid: str
    title: str
    state: str  # compat.OK, compat.FAILED, compat.BLOCKED
    repaired: bool = False
    detail: str = ""
    mean_lum: float = -1.0
    std_lum: float = -1.0


def analyze_screenshot(path):
    """Analiza una captura PNG/JPG y devuelve (ok, mean_lum, std_lum, motivo)."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) < 20:
        return False, -1.0, -1.0, "No se generó captura de pantalla"
    try:
        with Image.open(path) as img:
            rgb = img.convert("RGB")
            stat = ImageStat.Stat(rgb)
            mean_lum = sum(stat.mean) / 3.0
            std_lum = sum(stat.stddev) / 3.0
    except Exception as exc:
        return False, -1.0, -1.0, f"Captura ilegible: {exc}"

    if mean_lum < 2.5 and std_lum < 2.5:
        return False, mean_lum, std_lum, "Pantalla negra detectada"
    if std_lum < 1.2:
        return False, mean_lum, std_lum, "Imagen uniforme sin contenido (posible error de render)"
    return True, mean_lum, std_lum, ""


def detect_shader_error(log_text):
    """Extrae la primera línea de error fatal real del log del motor, o '' si no hay."""
    for raw in (log_text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if any(b in low for b in BENIGN_LOG_MARKERS):
            continue
        if any(m in low for m in FATAL_LOG_MARKERS):
            return line[:180]
    return ""


def probe_wallpaper(
    wid,
    *,
    engine_bin=None,
    assets_dir=None,
    workshop_dir=None,
    timeout=7.5,
    screenshot_delay=14,
):
    """Lanza `linux-wallpaperengine` en una ventana pequeña aislada y verifica su salida.

    Devuelve (ok: bool, detail: str, mean_lum: float, std_lum: float, returncode: int | None).
    """
    exe = engine_bin or config.engine_executable()
    assets = assets_dir or config.ASSETS_DIR
    wdir = os.path.join(workshop_dir or config.WORKSHOP_DIR, wid)
    if not os.path.isdir(wdir):
        return False, "Carpeta del wallpaper no encontrada", -1.0, -1.0, None

    fd, shot_path = tempfile.mkstemp(prefix=f"wpe_check_{wid}_", suffix=".png")
    os.close(fd)
    try:
        os.remove(shot_path)
    except OSError:
        pass

    cmd = [
        exe,
        "--window", "0x0x320x180",
        "--silent",
        "--screenshot", shot_path,
        "--screenshot-delay", str(screenshot_delay),
    ]
    if assets and os.path.isdir(assets):
        cmd[1:1] = ["--assets-dir", assets]
    cmd.append(wdir)

    log_chunks = []
    rc = None
    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rc = proc.poll()
            if rc is not None:
                break
            if os.path.isfile(shot_path) and os.path.getsize(shot_path) > 500:
                time.sleep(0.15)
                break
            time.sleep(0.15)
        if proc.poll() is None:
            proc.terminate()
            try:
                out, _ = proc.communicate(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, _ = proc.communicate(timeout=1.5)
        else:
            out, _ = proc.communicate(timeout=1.5)
        if out:
            log_chunks.append(out.decode("utf-8", errors="replace"))
        rc = proc.returncode if rc is None else rc
    except OSError as exc:
        return False, f"No se pudo lanzar el motor: {exc}", -1.0, -1.0, None
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception:
                pass

    log_text = "\n".join(log_chunks)
    shader_err = detect_shader_error(log_text)
    ok_img, mean_lum, std_lum, img_reason = analyze_screenshot(shot_path)

    try:
        if os.path.exists(shot_path):
            os.remove(shot_path)
    except OSError:
        pass

    if not ok_img:
        detail = shader_err or img_reason
        if rc not in (None, 0, -15, 143):
            detail = f"{detail} (código {rc})"
        return False, detail, mean_lum, std_lum, rc

    if shader_err:
        return False, f"Error de shader: {shader_err}", mean_lum, std_lum, rc

    return True, "", mean_lum, std_lum, rc


def _update_known_bad(wid, ok, detail="", returncode=None):
    with config.FileLock(os.path.join(config.CONF_DIR, "known_bad.lock")):
        known = config.load_known_bad()
        changed = False
        if ok:
            if wid in known:
                known.pop(wid, None)
                changed = True
        else:
            known[wid] = {
                "detected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "returncode": returncode if returncode is not None else -1,
                "detail": (detail or "Error detectado en comprobación")[:400],
            }
            changed = True
        if changed:
            config.atomic_write_json(config.KNOWN_BAD_FILE, known)


def check_wallpaper(
    wid,
    *,
    item=None,
    auto_repair=True,
    web_allowed=None,
    probe_fn=None,
    repair_fn=None,
    record_state=True,
):
    """Comprueba un wallpaper, intenta auto-reparar si falla y registra su estado."""
    title = (item or {}).get("title") or wid
    is_web = (item or {}).get("type") == "Web"
    if web_allowed is None:
        web_allowed = config.web_wallpapers_allowed()
    if is_web and not web_allowed:
        return CheckResult(
            wid=wid,
            title=title,
            state=compat.BLOCKED,
            detail="Fondos web desactivados",
        )

    probe = probe_fn or probe_wallpaper
    do_repair = repair_fn or (lambda w: repair.attempt_repair(w, fix_project=True, automatic=True))

    ok, detail, mean_lum, std_lum, rc = probe(wid)
    repaired = False

    if not ok and auto_repair:
        try:
            changed, repair_msg = do_repair(wid)
        except Exception as exc:
            changed, repair_msg = False, str(exc)
        if changed:
            ok2, detail2, mean2, std2, rc2 = probe(wid)
            mean_lum, std_lum, rc = mean2, std2, rc2
            if ok2:
                ok = True
                repaired = True
                detail = f"Auto-reparado: {repair_msg}" if repair_msg else "Auto-reparado"
            else:
                detail = detail2 or detail

    if record_state:
        source = "check_repaired" if repaired else "check"
        compat.record(wid, ok, detail=detail, source=source)
        _update_known_bad(wid, ok, detail=detail, returncode=rc)

    return CheckResult(
        wid=wid,
        title=title,
        state=compat.OK if ok else compat.FAILED,
        repaired=repaired,
        detail=detail,
        mean_lum=mean_lum,
        std_lum=std_lum,
    )


def select_targets(items, scope="untested", known_bad=None, history=None, hidden_ids=None):
    """Selecciona qué fondos de `items` se comprobarán según `scope` ('untested' | 'failed' | 'all')."""
    known_bad = known_bad if known_bad is not None else config.load_known_bad()
    history = history if history is not None else compat.load_history()
    hidden_ids = hidden_ids if hidden_ids is not None else config.load_hidden_ids()

    candidates = [
        it for it in items
        if not it.get("preset") and it.get("id") not in hidden_ids
    ]
    if scope == "failed":
        out = [
            it for it in candidates
            if it["id"] in known_bad
            or (isinstance(history.get(it["id"]), dict) and history[it["id"]].get("state") == compat.FAILED)
        ]
    elif scope == "untested":
        out = [
            it for it in candidates
            if it["id"] not in known_bad and it["id"] not in history
        ]
    else:
        out = list(candidates)

    # Más recientes primero (útil al comprobar recién descargados)
    out.sort(key=lambda it: it.get("mtime", 0), reverse=True)
    return out


class HealthCheckRunner:
    """Ejecuta comprobaciones en un hilo de fondo con progreso y cancelación limpia."""

    def __init__(self, items, *, auto_repair=True, on_item=None, on_done=None, check_fn=None):
        self.items = list(items)
        self.auto_repair = bool(auto_repair)
        self.on_item = on_item
        self.on_done = on_done
        self._check_fn = check_fn or check_wallpaper
        self._cancel = threading.Event()
        self._thread = None
        self.results = []

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def cancel(self):
        self._cancel.set()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def join(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _run(self):
        total = len(self.items)
        for idx, item in enumerate(self.items, start=1):
            if self._cancel.is_set():
                break
            res = self._check_fn(item["id"], item=item, auto_repair=self.auto_repair)
            self.results.append(res)
            if self.on_item:
                self.on_item(idx, total, res)
        if self.on_done:
            self.on_done(list(self.results), self._cancel.is_set())
