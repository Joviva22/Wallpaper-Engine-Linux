"""Cliente de la Steam Web API (busqueda en el Workshop de Wallpaper Engine)
y descarga de items con steamcmd."""
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import tempfile
import urllib.request
import urllib.parse
import urllib.error

from PIL import Image

from .classify import KNOWN_TAGS as CLASSIFY_KNOWN_TAGS
from .config import (
    CONFIG, save_config, STEAM_LIB, WORKSHOP_DIR, THUMB_SIZE, compose_thumb,
    WORKSHOP_THUMB_CACHE, APPID, STEAM_API_QUERYFILES,
)

class SteamApiError(Exception):
    pass


# Categorias de etiquetas conocidas del Workshop de Wallpaper Engine (visibles en su pagina
# de busqueda). La clasificacion de edad no es una etiqueta normal expuesta por la API, asi
# que esa se filtra en el cliente comprobando las etiquetas devueltas por cada resultado.
KNOWN_TAGS = list(CLASSIFY_KNOWN_TAGS)
RATING_TAGS = ["Everyone", "Questionable", "Mature"]

# Ventanas de tiempo para "mas popular en..." (k_PublishedFileQueryType_RankedByTrend = 3),
# igual que el filtro "Popular esta semana/mes/..." de la pagina web del Workshop.
POPULARITY_OPTIONS = {
    "Mas votados (todo el tiempo)": (0, None),
    "Popular hoy": (3, 1),
    "Popular esta semana": (3, 7),
    "Popular este mes": (3, 30),
    "Popular en medio año": (3, 180),
    "Popular este año": (3, 365),
}


def steam_api_search(api_key, search_text, required_tags=None, query_type=0, days=None, page=1, per_page=50):
    if search_text:
        query_type = 12  # RankedByTextSearch tiene prioridad sobre la popularidad elegida
    params = {
        "key": api_key,
        "appid": APPID,
        "numperpage": str(per_page),
        "page": str(page),
        "query_type": str(query_type),
        "return_vote_data": "false",
        "return_tags": "true",
        "return_short_description": "false",
        "strip_description_bbcode": "true",
    }
    if search_text:
        params["search_text"] = search_text
    for i, tag in enumerate(required_tags or []):
        params[f"requiredtags[{i}]"] = tag
    if required_tags:
        params["match_all_tags"] = "true"
    if days:
        params["days"] = str(days)

    url = STEAM_API_QUERYFILES + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        raise SteamApiError(f"Error HTTP {e.code} de la API de Steam (revisa tu API key)") from e
    except Exception as e:
        # La URL (con la API key) puede aparecer en el texto de la excepcion.
        raise SteamApiError(f"No se pudo contactar la API de Steam: {str(e).replace(api_key, '***')}") from e

    response = data.get("response", {})
    return response.get("total", 0), response.get("publishedfiledetails", [])


def steam_api_search_multi(api_key, search_text, required_tags, ratings, query_type=0, days=None, page=1, per_page=50):
    """Etiquetas: deben estar TODAS presentes (AND). Clasificaciones: basta con UNA (OR) -
    como un item solo tiene una clasificacion, combinarlas exige una llamada por cada una
    (maximo 3) y fusionar resultados, ya que la API no soporta AND-de-ORes en una sola query."""
    required_tags = list(required_tags or [])
    ratings = list(ratings or [])

    if len(ratings) <= 1:
        combined = required_tags + ratings
        return steam_api_search(
            api_key, search_text, required_tags=combined,
            query_type=query_type, days=days, page=page, per_page=per_page,
        )

    per_rating = max(1, per_page // len(ratings))
    total_sum = 0
    merged = []
    seen_ids = set()
    for rating in ratings:
        combined = required_tags + [rating]
        t, items = steam_api_search(
            api_key, search_text, required_tags=combined,
            query_type=query_type, days=days, page=page, per_page=per_rating,
        )
        total_sum += t
        for item in items:
            wid = item.get("publishedfileid")
            if wid and wid not in seen_ids:
                seen_ids.add(wid)
                merged.append(item)
    return total_sum, merged


MAX_THUMB_BYTES = 10 * 1024 * 1024


def download_workshop_thumb(wid, url):
    dest = os.path.join(WORKSHOP_THUMB_CACHE, f"{wid}.png")
    if os.path.isfile(dest):
        return dest
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        return None
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(dir=WORKSHOP_THUMB_CACHE, prefix=".thumb-", suffix=".tmp")
        os.close(fd)
        # Con timeout y tope de tamano: una conexion colgada o un archivo enorme no
        # deben bloquear el hilo ni llenar el disco/memoria.
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = resp.read(MAX_THUMB_BYTES + 1)
        if len(data) > MAX_THUMB_BYTES:
            return None
        with open(tmp_path, "wb") as f:
            f.write(data)
        with Image.open(tmp_path) as source:
            img = source.convert("RGB")
        canvas = compose_thumb(img)
        canvas.save(tmp_path, "PNG")
        os.replace(tmp_path, dest)
        return dest
    except Exception:
        return None
    finally:
        try:
            if tmp_path is not None:
                os.remove(tmp_path)
        except OSError:
            pass


def is_already_downloaded(wid):
    return os.path.isfile(os.path.join(WORKSHOP_DIR, wid, "project.json"))


def verify_workshop_download(wid):
    """Comprueba en disco que el wallpaper realmente quedo instalado, en vez de
    fiarse solo del texto que imprime steamcmd. Devuelve (ok, detalle)."""
    folder = os.path.join(WORKSHOP_DIR, wid)
    project_path = os.path.join(folder, "project.json")
    if not os.path.isfile(project_path):
        return False, f"No se encontro {project_path} tras la descarga"
    try:
        with open(project_path, encoding="utf-8", errors="ignore") as f:
            data = json.load(f)
        return True, data.get("title", wid)
    except Exception as e:
        return False, f"project.json presente pero ilegible: {e}"


def format_size(num_bytes):
    if not num_bytes:
        return "tamaño desconocido"
    try:
        mb = int(num_bytes) / (1024 * 1024)
    except (TypeError, ValueError):
        return "tamaño desconocido"
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


_DOWNLOADED_TO_RE = re.compile(r'Success\.\s+Downloaded item\s+\d+\s+to\s+"([^"]+)"')
_AUTH_ERROR_MARKERS = (
    "cached credentials not found",
    "invalid password",
    "account logon denied",
    "two-factor",
    "steam guard",
    "failed (invalid login)",
    "failed (access denied)",
    "access denied",
    "rate limit exceeded",
    "password:",
)
_TERMINAL_CMD_TEMPLATES = (
    ("konsole", lambda cmd: ["konsole", "-e", "bash", "-lc", cmd]),
    ("kitty", lambda cmd: ["kitty", "bash", "-lc", cmd]),
    ("alacritty", lambda cmd: ["alacritty", "-e", "bash", "-lc", cmd]),
    ("ghostty", lambda cmd: ["ghostty", "-e", "bash", "-lc", cmd]),
    ("wezterm", lambda cmd: ["wezterm", "start", "--", "bash", "-lc", cmd]),
    ("foot", lambda cmd: ["foot", "bash", "-lc", cmd]),
    ("gnome-terminal", lambda cmd: ["gnome-terminal", "--", "bash", "-lc", cmd]),
    ("xfce4-terminal", lambda cmd: ["xfce4-terminal", "-x", "bash", "-lc", cmd]),
    ("xterm", lambda cmd: ["xterm", "-e", "bash", "-lc", cmd]),
)


def get_steam_username():
    val = CONFIG.get("steam_username")
    return val.strip() if isinstance(val, str) and val.strip() else ""


def set_steam_username(username):
    clean = (username or "").strip()
    if clean:
        CONFIG["steam_username"] = clean
    else:
        CONFIG.pop("steam_username", None)
    save_config(CONFIG)
    return clean


def launch_steamcmd_login_terminal(username):
    """Abre un terminal interactivo ejecutando `steamcmd +login <usuario> +quit`
    para que Valve guarde el token oficial en la cache de Steam (esta app nunca
    pide ni guarda contraseñas). Devuelve (ok, detalle)."""
    clean = (username or "").strip()
    if not clean or any(ch.isspace() for ch in clean):
        return False, "Introduce un nombre de usuario de Steam válido (sin espacios)."
    if not shutil.which("steamcmd"):
        return False, "steamcmd no está instalado en el sistema."

    quoted_user = shlex.quote(clean)
    shell_cmd = (
        f"echo '=== Inicio de sesión oficial en SteamCMD ({clean}) ==='; "
        "echo 'Introduce tu contraseña y aprueba Steam Guard si te lo pide.'; "
        "echo 'Elegir Fondo nunca lee ni guarda tu contraseña.'; echo ''; "
        f"steamcmd +login {quoted_user} +quit; "
        "echo ''; read -rp 'Pulsa Enter para cerrar esta ventana...'"
    )
    for binary, builder in _TERMINAL_CMD_TEMPLATES:
        if shutil.which(binary):
            try:
                subprocess.Popen(builder(shell_cmd))
                return True, f"Terminal abierto ({binary}). Completa el inicio de sesión de Steam."
            except Exception as e:
                return False, f"No se pudo abrir {binary}: {e}"
    return False, f"No se encontró un emulador de terminal. Ejecuta manualmente: steamcmd +login {clean} +quit"


def _relocate_downloaded_item(wid, reported_path):
    """Si steamcmd descargó el item en otra ruta (p.ej. ~/.local/share/Steam)
    en vez de WORKSHOP_DIR, lo mueve limpiamente a WORKSHOP_DIR/<wid>."""
    target = os.path.join(WORKSHOP_DIR, wid)
    if os.path.isfile(os.path.join(target, "project.json")):
        return True
    candidates = []
    if reported_path:
        candidates.append(reported_path)
    candidates.append(os.path.expanduser(f"~/.local/share/Steam/steamapps/workshop/content/{APPID}/{wid}"))
    for src in candidates:
        if not src or os.path.abspath(src) == os.path.abspath(target):
            continue
        if os.path.isfile(os.path.join(src, "project.json")):
            os.makedirs(WORKSHOP_DIR, exist_ok=True)
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)
            shutil.move(src, target)
            return True
    return False


def download_workshop_item_detailed(wid, log_callback, max_attempts=3, username=None):
    """Descarga un item del Workshop vía steamcmd. Devuelve (ok, code, message):
    code ∈ {'ok', 'missing_steamcmd', 'invalid_id', 'anonymous_blocked', 'login_required', 'failed'}."""
    if not str(wid).isdigit():
        msg = f"ID de Workshop inválido: {wid}"
        log_callback(msg + "\n")
        return False, "invalid_id", msg
    if not shutil.which("steamcmd"):
        msg = "steamcmd no está instalado. Instálalo o usa 'Abrir en Steam'."
        log_callback(msg + "\n")
        return False, "missing_steamcmd", msg

    login_user = (username if username is not None else get_steam_username()).strip() or "anonymous"
    is_anonymous = login_user.lower() == "anonymous"
    cmd = [
        "steamcmd",
        "+force_install_dir", STEAM_LIB,
        "+login", login_user,
        "+workshop_download_item", APPID, str(wid),
        "+quit",
    ]

    attempts = 1 if is_anonymous else max_attempts
    last_error = ""
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            log_callback(f"\nReintentando descarga ({attempt}/{attempts})...\n")
        log_callback(f"Ejecutando: {' '.join(cmd)}\n")
        success = False
        failed = False
        auth_error = False
        reported_path = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
            for line in proc.stdout:
                log_callback(line)
                m = _DOWNLOADED_TO_RE.search(line)
                if m:
                    success = True
                    reported_path = m.group(1)
                elif "Success. Downloaded item" in line:
                    success = True
                stripped = line.strip()
                low = stripped.lower()
                if stripped.startswith("ERROR!"):
                    failed = True
                    last_error = stripped
                if any(marker in low for marker in _AUTH_ERROR_MARKERS):
                    auth_error = True
                    last_error = stripped
            proc.wait()
        except Exception as e:
            msg = f"Error al ejecutar steamcmd: {e}"
            log_callback(msg + "\n")
            return False, "failed", msg

        if success and not failed:
            _relocate_downloaded_item(str(wid), reported_path)
            return True, "ok", "Descarga completada"

        if is_anonymous:
            msg = (
                "Valve bloquea las descargas anónimas del Workshop de Wallpaper Engine "
                "(Access Denied). Configura tu usuario de Steam o usa 'Abrir en Steam'."
            )
            log_callback(f"\n⚠ {msg}\n")
            return False, "anonymous_blocked", msg

        if auth_error:
            msg = (
                f"La sesión guardada de steamcmd para '{login_user}' requiere iniciar sesión "
                f"de nuevo ({last_error or 'autenticación requerida'})."
            )
            log_callback(f"\n⚠ {msg}\n")
            return False, "login_required", msg

        if attempt < attempts:
            time.sleep(3)

    return False, "failed", last_error or "steamcmd no confirmó la descarga (revisa el registro)"


def download_workshop_item(wid, log_callback, max_attempts=3, username=None):
    ok, _code, _msg = download_workshop_item_detailed(
        wid, log_callback, max_attempts=max_attempts, username=username
    )
    return ok
