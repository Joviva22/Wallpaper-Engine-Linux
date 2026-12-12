"""Widgets y estilos GTK reutilizables: temas oscuros/claro dinámicos (CSS),
imágenes redondeadas con Cairo (con animación GIF/WebP en hover), extracción de
color dominante, toasts flotantes, marcos con título, botones con icono,
desplegables multi-selección, chips/pestañas y la tarjeta de wallpaper."""
import colorsys
import math
import os
import subprocess
import urllib.parse

import cairo
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk, GdkPixbuf, Pango

from .config import APPID, THUMB_SIZE

CARD_SIZE = THUMB_SIZE
CARD_SIZES = {
    "S": (208, 117),
    "M": (272, 153),
    "L": (352, 198),
}
DEFAULT_CARD_SIZE_KEY = "M"

THEME_PRESETS = {
    "obsidian": {
        "label": "Obsidiana (oscuro)",
        "light": False,
        "bg": "#15161d",
        "surface": "#1e202b",
        "surface_alt": "#292c3b",
        "surface_hover": "#323649",
        "border": "alpha(#ffffff, 0.09)",
        "border_strong": "alpha(#ffffff, 0.16)",
        "accent": "#7c6cf0",
        "accent_hover": "#9587f7",
        "text": "#eef0f7",
        "text_dim": "#9ea3bc",
        "danger": "#e05d6f",
    },
    "oled": {
        "label": "Negro OLED",
        "light": False,
        "bg": "#09090d",
        "surface": "#12131a",
        "surface_alt": "#1c1e29",
        "surface_hover": "#252838",
        "border": "alpha(#ffffff, 0.08)",
        "border_strong": "alpha(#ffffff, 0.16)",
        "accent": "#8b7cf6",
        "accent_hover": "#a498fa",
        "text": "#f3f4fa",
        "text_dim": "#969bb3",
        "danger": "#e86173",
    },
    "catppuccin": {
        "label": "Catppuccin Mocha",
        "light": False,
        "bg": "#181825",
        "surface": "#1e1e2e",
        "surface_alt": "#313244",
        "surface_hover": "#45475a",
        "border": "alpha(#cdd6f4, 0.10)",
        "border_strong": "alpha(#cdd6f4, 0.18)",
        "accent": "#cba6f7",
        "accent_hover": "#d9befa",
        "text": "#cdd6f4",
        "text_dim": "#a6adc8",
        "danger": "#f38ba8",
    },
    "nord": {
        "label": "Nord",
        "light": False,
        "bg": "#242933",
        "surface": "#2e3440",
        "surface_alt": "#3b4252",
        "surface_hover": "#434c5e",
        "border": "alpha(#eceff4, 0.10)",
        "border_strong": "alpha(#eceff4, 0.18)",
        "accent": "#88c0d0",
        "accent_hover": "#9fd0de",
        "text": "#eceff4",
        "text_dim": "#aeb7c8",
        "danger": "#bf616a",
    },
    "light": {
        "label": "Claro",
        "light": True,
        "bg": "#eff1f6",
        "surface": "#ffffff",
        "surface_alt": "#e6e9f2",
        "surface_hover": "#dce0ec",
        "border": "alpha(#181c2b, 0.10)",
        "border_strong": "alpha(#181c2b, 0.18)",
        "accent": "#6252e0",
        "accent_hover": "#7667eb",
        "text": "#1b1e2b",
        "text_dim": "#5f657d",
        "danger": "#d14357",
    },
}
DEFAULT_THEME = "obsidian"

COLOR_BUCKETS = (
    ("blue", "Azul", "#3b82f6"),
    ("purple", "Morado", "#9b6cf3"),
    ("red", "Rojo / Rosa", "#ef5370"),
    ("warm", "Cálido", "#f59e0b"),
    ("green", "Verde", "#22c55e"),
    ("dark", "Oscuro", "#1d2230"),
    ("light", "Claro", "#e2e8f0"),
)
COLOR_BUCKET_LABELS = {k: lbl for k, lbl, _ in COLOR_BUCKETS}


def _lighten_hex(hex_color, factor=0.14):
    """Aclara un color #rrggbb para el estado hover."""
    try:
        h = hex_color.lstrip("#")
        r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
        hue, lit, sat = colorsys.rgb_to_hls(r, g, b)
        lit = min(0.82, lit + factor)
        nr, ng, nb = colorsys.hls_to_rgb(hue, lit, sat)
        return f"#{int(nr * 255):02x}{int(ng * 255):02x}{int(nb * 255):02x}"
    except Exception:
        return hex_color


def extract_dominant_color(pixbuf_or_path, is_light_theme=False):
    """Extrae un color de acento vibrante y equilibrado (#rrggbb) de un GdkPixbuf
    o ruta de imagen, acotando luminosidad/saturación para mantener legibilidad."""
    pixbuf = None
    if isinstance(pixbuf_or_path, GdkPixbuf.Pixbuf):
        pixbuf = pixbuf_or_path
    elif isinstance(pixbuf_or_path, str) and os.path.isfile(pixbuf_or_path):
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(pixbuf_or_path, 24, 24, False)
        except Exception:
            return None
    if pixbuf is None:
        return None

    try:
        small = pixbuf.scale_simple(24, 24, GdkPixbuf.InterpType.BILINEAR)
        if small is None:
            return None
        pixels = small.get_pixels()
        n_ch = small.get_n_channels()
        rowstride = small.get_rowstride()
        w, h = small.get_width(), small.get_height()
    except Exception:
        return None

    buckets = {}
    for y in range(h):
        row_off = y * rowstride
        for x in range(w):
            off = row_off + x * n_ch
            r = pixels[off] / 255.0
            g = pixels[off + 1] / 255.0
            b = pixels[off + 2] / 255.0
            if n_ch == 4 and pixels[off + 3] < 40:
                continue
            max_c = max(r, g, b)
            min_c = min(r, g, b)
            sat = (max_c - min_c) / max_c if max_c > 1e-4 else 0.0
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            # Priorizar colores vivos y evitar negros/blancos puros
            lum_penalty = 0.25 if (lum < 0.08 or lum > 0.94) else 1.0
            weight = (0.35 + 2.5 * sat) * lum_penalty
            key = (pixels[off] >> 5, pixels[off + 1] >> 5, pixels[off + 2] >> 5)
            acc = buckets.get(key)
            if acc is None:
                buckets[key] = [r * weight, g * weight, b * weight, weight]
            else:
                acc[0] += r * weight
                acc[1] += g * weight
                acc[2] += b * weight
                acc[3] += weight

    if not buckets:
        return None
    best = max(buckets.values(), key=lambda v: v[3])
    r, g, b = best[0] / best[3], best[1] / best[3], best[2] / best[3]
    hue, lit, sat = colorsys.rgb_to_hls(r, g, b)
    # Normalizar para que quede siempre agradable como color de acento UI
    sat = max(0.38, min(0.82, sat))
    lit = max(0.40, min(0.56, lit)) if is_light_theme else max(0.54, min(0.68, lit))
    nr, ng, nb = colorsys.hls_to_rgb(hue, lit, sat)
    return f"#{int(nr * 255):02x}{int(ng * 255):02x}{int(nb * 255):02x}"


def classify_dominant_color(pixbuf_or_path):
    """Clasifica una miniatura en uno de los 7 grupos cromáticos de COLOR_BUCKETS
    (blue, purple, red, warm, green, dark, light) para filtrar por color dominante."""
    pixbuf = None
    if isinstance(pixbuf_or_path, GdkPixbuf.Pixbuf):
        pixbuf = pixbuf_or_path
    elif isinstance(pixbuf_or_path, str) and os.path.isfile(pixbuf_or_path):
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(pixbuf_or_path, 16, 16, False)
        except Exception:
            return None
    if pixbuf is None:
        return None

    try:
        small = pixbuf.scale_simple(16, 16, GdkPixbuf.InterpType.BILINEAR)
        if small is None:
            return None
        pixels = small.get_pixels()
        n_ch = small.get_n_channels()
        rowstride = small.get_rowstride()
        w, h = small.get_width(), small.get_height()
    except Exception:
        return None

    total_lum = 0.0
    total_sat = 0.0
    count = 0
    buckets = {}
    for y in range(h):
        row_off = y * rowstride
        for x in range(w):
            off = row_off + x * n_ch
            if n_ch == 4 and pixels[off + 3] < 40:
                continue
            r = pixels[off] / 255.0
            g = pixels[off + 1] / 255.0
            b = pixels[off + 2] / 255.0
            max_c = max(r, g, b)
            min_c = min(r, g, b)
            sat = (max_c - min_c) / max_c if max_c > 1e-4 else 0.0
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            total_lum += lum
            total_sat += sat
            count += 1
            if sat >= 0.16 and 0.07 <= lum <= 0.94:
                key = (pixels[off] >> 5, pixels[off + 1] >> 5, pixels[off + 2] >> 5)
                weight = 0.5 + 2.5 * sat
                acc = buckets.get(key)
                if acc is None:
                    buckets[key] = [r * weight, g * weight, b * weight, weight]
                else:
                    acc[0] += r * weight
                    acc[1] += g * weight
                    acc[2] += b * weight
                    acc[3] += weight

    if count == 0:
        return None
    avg_lum = total_lum / count
    avg_sat = total_sat / count

    if avg_sat < 0.14 or not buckets:
        return "light" if avg_lum >= 0.52 else "dark"

    best = max(buckets.values(), key=lambda v: v[3])
    br, bg, bb = best[0] / best[3], best[1] / best[3], best[2] / best[3]
    hue, _lit, best_sat = colorsys.rgb_to_hls(br, bg, bb)

    if avg_lum < 0.14 and best_sat < 0.45:
        return "dark"
    if avg_lum > 0.82 and best_sat < 0.35:
        return "light"

    deg = hue * 360.0
    if deg < 22.0 or deg >= 320.0:
        return "red"
    if deg < 68.0:
        return "warm"
    if deg < 168.0:
        return "green"
    if deg < 252.0:
        return "blue"
    return "purple"


def build_css(theme_name=DEFAULT_THEME, accent_hex=None, style_density="rounded"):
    """Genera el CSS completo para el tema elegido, acento opcional y estilo de bordes."""
    preset = THEME_PRESETS.get(theme_name, THEME_PRESETS[DEFAULT_THEME])
    accent = accent_hex if (isinstance(accent_hex, str) and accent_hex.startswith("#") and len(accent_hex) == 7) else preset["accent"]
    accent_hover = _lighten_hex(accent, 0.10) if accent != preset["accent"] else preset["accent_hover"]
    is_light = preset["light"]
    compact = (style_density == "compact")
    r_card = 8 if compact else 14
    r_btn = 6 if compact else 9
    r_panel = 8 if compact else 12
    toast_bg = "alpha(#181a24, 0.94)" if not is_light else "alpha(#1f2230, 0.94)"
    header_bg = preset["surface"]
    card_shadow = "0 6px 18px alpha(#000000, 0.34)" if not is_light else "0 6px 16px alpha(#181c2b, 0.14)"
    hover_card_bg = "alpha(@wpe_accent, 0.10)" if not is_light else "alpha(@wpe_accent, 0.08)"

    return f"""
@define-color wpe_bg {preset['bg']};
@define-color wpe_surface {preset['surface']};
@define-color wpe_surface_alt {preset['surface_alt']};
@define-color wpe_surface_hover {preset['surface_hover']};
@define-color wpe_border {preset['border']};
@define-color wpe_border_strong {preset['border_strong']};
@define-color wpe_accent {accent};
@define-color wpe_accent_hover {accent_hover};
@define-color wpe_text {preset['text']};
@define-color wpe_text_dim {preset['text_dim']};
@define-color wpe_danger {preset['danger']};

window {{
    background-color: @wpe_bg;
    color: @wpe_text;
    font-size: 10pt;
}}

headerbar.wpe-headerbar {{
    background-image: none;
    background-color: {header_bg};
    color: @wpe_text;
    border-bottom: 1px solid @wpe_border;
    box-shadow: none;
    padding: 6px 12px;
    min-height: 48px;
}}
headerbar.wpe-headerbar .title {{
    font-weight: 700;
    font-size: 11pt;
    color: @wpe_text;
}}
headerbar.wpe-headerbar .subtitle {{
    font-size: 8.5pt;
    color: @wpe_text_dim;
}}

popover {{
    background-color: @wpe_surface;
    color: @wpe_text;
    border: 1px solid @wpe_border_strong;
    border-radius: 12px;
    box-shadow: 0 10px 28px alpha(#000000, 0.36);
}}

label {{ color: @wpe_text; }}
label.dim-label {{ color: @wpe_text_dim; }}

.wpe-frame-title {{
    color: @wpe_accent_hover;
    font-weight: 700;
    padding: 0 4px;
}}

frame {{
    background-color: @wpe_surface;
    border: 1px solid @wpe_border;
    border-radius: 10px;
    padding: 2px;
}}
frame > border {{ border: none; }}

button {{
    background-image: none;
    background-color: @wpe_surface_alt;
    color: @wpe_text;
    border: 1px solid @wpe_border;
    border-radius: {r_btn}px;
    padding: 6px 12px;
    box-shadow: none;
    transition: background-color 140ms ease, border-color 140ms ease;
}}
button:hover {{
    background-color: @wpe_surface_hover;
    border-color: alpha(@wpe_accent, 0.65);
}}
button:active {{ background-color: alpha(@wpe_accent, 0.36); }}
button.suggested-action {{
    background-color: @wpe_accent;
    color: #ffffff;
    border: 1px solid transparent;
    font-weight: 600;
}}
button.suggested-action label {{ color: #ffffff; }}
button.suggested-action:hover {{
    background-color: @wpe_accent_hover;
    border-color: transparent;
}}
button.wpe-destructive {{
    background-color: alpha(@wpe_danger, 0.14);
    color: @wpe_danger;
    border: 1px solid alpha(@wpe_danger, 0.30);
}}
button.wpe-destructive label {{ color: @wpe_danger; }}
button.wpe-destructive:hover {{
    background-color: alpha(@wpe_danger, 0.28);
    border-color: @wpe_danger;
}}

entry, spinbutton {{
    background-color: @wpe_surface_alt;
    color: @wpe_text;
    border: 1px solid @wpe_border;
    border-radius: 9px;
    padding: 6px 10px;
    caret-color: @wpe_text;
    box-shadow: none;
    transition: border-color 140ms ease, background-color 140ms ease;
}}
entry:focus, spinbutton:focus {{
    border-color: @wpe_accent;
    background-color: @wpe_surface;
}}

combobox button {{
    background-color: @wpe_surface_alt;
    border: 1px solid @wpe_border;
    border-radius: 8px;
}}
combobox window menu, menu {{
    background-color: @wpe_surface;
    color: @wpe_text;
    border: 1px solid @wpe_border_strong;
    border-radius: 10px;
    padding: 4px;
}}
menu menuitem {{
    border-radius: 6px;
    padding: 6px 10px;
}}
menu menuitem:hover {{
    background-color: alpha(@wpe_accent, 0.25);
}}

checkbutton, radiobutton {{ color: @wpe_text; }}
checkbutton check, radiobutton radio {{
    background-color: @wpe_surface_alt;
    border: 1px solid @wpe_border_strong;
    border-radius: 4px;
}}
checkbutton check:checked, radiobutton radio:checked {{
    background-color: @wpe_accent;
    border-color: @wpe_accent;
}}

scrolledwindow {{
    border: 1px solid @wpe_border;
    border-radius: 12px;
    background-color: @wpe_surface;
}}
scrolledwindow.wpe-borderless-scroll {{
    border: none;
    border-radius: 0;
    background-color: transparent;
}}
scrolledwindow undershoot, scrolledwindow overshoot {{ background: none; }}

/* Scrollbars modernas finas */
scrollbar {{
    background-color: transparent;
    border: none;
}}
scrollbar slider {{
    min-width: 6px;
    min-height: 28px;
    margin: 3px;
    border-radius: 999px;
    background-color: alpha(@wpe_text_dim, 0.28);
    transition: background-color 150ms ease, min-width 150ms ease;
}}
scrollbar slider:hover {{
    min-width: 9px;
    background-color: alpha(@wpe_accent, 0.70);
}}
scrollbar.horizontal slider {{
    min-height: 6px;
    min-width: 28px;
}}

iconview {{
    background-color: transparent;
    color: @wpe_text;
}}
iconview .cell {{
    border-radius: 10px;
    padding: 4px;
}}
iconview .cell:selected {{
    background-color: alpha(@wpe_accent, 0.35);
    color: @wpe_text;
}}

treeview {{
    background-color: @wpe_surface;
    color: @wpe_text;
    border-radius: 8px;
}}
treeview:selected {{
    background-color: alpha(@wpe_accent, 0.35);
    color: @wpe_text;
}}
treeview header button {{
    background-color: @wpe_surface_alt;
    border-radius: 0;
}}

textview, textview text {{
    background-color: @wpe_surface;
    color: @wpe_text_dim;
    border-radius: 8px;
    font-family: monospace;
    font-size: 9pt;
}}

progressbar trough {{ background-color: @wpe_surface_alt; border-radius: 999px; }}
progressbar progress {{ background-color: @wpe_accent; border-radius: 999px; }}

/* Cuadricula de tarjetas de wallpaper */
flowbox {{
    background-color: transparent;
    padding: 10px;
}}
flowboxchild {{
    border-radius: {r_card}px;
    padding: 6px;
    border: 2px solid transparent;
    background-color: transparent;
    transition: background-color 150ms ease, border-color 150ms ease, box-shadow 150ms ease;
}}
flowboxchild:hover {{
    background-color: {hover_card_bg};
    border-color: alpha(@wpe_accent, 0.32);
    box-shadow: {card_shadow};
}}
flowboxchild:selected {{
    background-color: alpha(@wpe_accent, 0.20);
    border-color: @wpe_accent;
    box-shadow: {card_shadow};
}}
.wpe-card-title {{
    font-weight: 600;
    font-size: 9.8pt;
}}
.wpe-card-subtitle {{ font-size: 8.4pt; }}

/* Insignias semanticas sobre la portada */
.wpe-badge {{
    background-color: alpha(#0b0c12, 0.72);
    color: #f2f4fa;
    font-size: 7.8pt;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
    margin: 7px;
    border: 1px solid alpha(#ffffff, 0.12);
}}
.wpe-badge-bad {{
    background-color: alpha(#c93b4f, 0.88);
    color: #ffffff;
    border-color: alpha(#ffffff, 0.18);
}}
.wpe-badge-warn {{
    background-color: alpha(#c7811f, 0.88);
    color: #ffffff;
    border-color: alpha(#ffffff, 0.18);
}}
.wpe-badge-ok {{
    background-color: alpha(#228b5a, 0.82);
    color: #ffffff;
    border-color: alpha(#ffffff, 0.16);
}}
.wpe-type-pill {{
    font-size: 7.5pt;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
    margin: 7px;
    border: 1px solid alpha(#ffffff, 0.14);
}}
.wpe-type-scene {{
    background-color: alpha(#6d5ae6, 0.78);
    color: #ffffff;
}}
.wpe-type-video {{
    background-color: alpha(#1b8ca8, 0.80);
    color: #ffffff;
}}
.wpe-type-web {{
    background-color: alpha(#c7771e, 0.82);
    color: #ffffff;
}}

.wpe-active-pill {{
    background-color: @wpe_accent;
    color: #ffffff;
    font-size: 7.8pt;
    font-weight: 700;
    padding: 3px 9px;
    border-radius: 999px;
    margin: 7px;
    box-shadow: 0 2px 8px alpha(#000000, 0.40);
}}
.wpe-applying-pill {{
    background-color: alpha(#0b0c12, 0.86);
    color: #ffffff;
    border: 1px solid @wpe_accent;
    border-radius: 999px;
    padding: 3px 10px;
    margin: 7px;
    box-shadow: 0 2px 10px alpha(#000000, 0.48);
}}
.wpe-applying-pill label {{
    color: #ffffff;
    font-size: 7.8pt;
    font-weight: 700;
}}
.wpe-overlay-title {{
    color: #ffffff;
    font-weight: 700;
    font-size: 9.4pt;
    margin: 0 10px 8px 10px;
    text-shadow: 0 1px 4px alpha(#000000, 0.88);
}}

button.wpe-showcase-btn {{
    padding: 5px 9px;
}}
button.wpe-showcase-btn:checked {{
    background-color: @wpe_accent;
    color: #ffffff;
    border-color: @wpe_accent;
}}
button.wpe-showcase-btn:checked label {{ color: #ffffff; }}

/* Circulos de filtro por color dominante */
button.wpe-color-dot {{
    border-radius: 999px;
    min-width: 20px;
    min-height: 20px;
    padding: 0;
    border: 2px solid alpha(#ffffff, 0.22);
    transition: border-color 140ms ease, box-shadow 140ms ease;
}}
button.wpe-color-dot:hover {{
    border-color: #ffffff;
    box-shadow: 0 0 0 2px alpha(@wpe_accent, 0.45);
}}
button.wpe-color-dot:checked {{
    border: 2px solid #ffffff;
    box-shadow: 0 0 0 2px @wpe_accent;
}}
button.wpe-color-dot-blue   {{ background-color: #3b82f6; }}
button.wpe-color-dot-purple {{ background-color: #9b6cf3; }}
button.wpe-color-dot-red    {{ background-color: #ef5370; }}
button.wpe-color-dot-warm   {{ background-color: #f59e0b; }}
button.wpe-color-dot-green  {{ background-color: #22c55e; }}
button.wpe-color-dot-dark   {{ background-color: #1d2230; }}
button.wpe-color-dot-light  {{ background-color: #e2e8f0; }}

button.wpe-heart {{
    background-color: alpha(#0b0c12, 0.56);
    color: #ffffff;
    border-radius: 999px;
    padding: 5px;
    margin: 7px;
    border: 1px solid alpha(#ffffff, 0.12);
    min-width: 0;
    min-height: 0;
}}
button.wpe-heart:hover {{
    background-color: alpha(@wpe_accent, 0.78);
}}
button.wpe-heart:checked, button.wpe-heart:checked:hover {{
    background-color: @wpe_accent;
    border-color: alpha(#ffffff, 0.25);
}}

.wpe-hover-bar {{
    background-color: alpha(#0b0c12, 0.72);
    border: 1px solid alpha(#ffffff, 0.16);
    border-radius: 999px;
    padding: 3px 5px;
    box-shadow: 0 4px 16px alpha(#000000, 0.45);
}}
.wpe-hover-bar button {{
    min-width: 0;
    min-height: 0;
    padding: 7px;
    border-radius: 999px;
    border: none;
    background-color: transparent;
    color: #ffffff;
}}
.wpe-hover-bar button:hover {{ background-color: alpha(@wpe_accent, 0.75); }}

button.wpe-card-menu {{
    background-color: alpha(#0b0c12, 0.56);
    color: #ffffff;
    border-radius: 999px;
    padding: 3px;
    margin: 7px;
    border: 1px solid alpha(#ffffff, 0.12);
    min-width: 0;
    min-height: 0;
}}
button.wpe-card-menu:hover {{ background-color: alpha(@wpe_accent, 0.75); }}

/* Chips (monitores), filtros activos y zoom */
button.wpe-chip {{
    border-radius: 999px;
    padding: 4px 12px;
    font-size: 9pt;
}}
button.wpe-chip:checked label {{ color: #ffffff; }}
button.wpe-chip:checked {{
    background-color: @wpe_accent;
    color: #ffffff;
    border-color: @wpe_accent;
}}
button.wpe-zoom-btn {{
    padding: 4px 9px;
    font-size: 8.5pt;
    font-weight: 700;
    border-radius: 0;
    min-width: 28px;
}}
button.wpe-zoom-btn:first-child {{
    border-top-left-radius: 8px;
    border-bottom-left-radius: 8px;
}}
button.wpe-zoom-btn:last-child {{
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
}}
button.wpe-zoom-btn:checked {{
    background-color: @wpe_accent;
    color: #ffffff;
    border-color: @wpe_accent;
}}
button.wpe-zoom-btn:checked label {{ color: #ffffff; }}

button.wpe-filter-chip {{
    background-color: alpha(@wpe_accent, 0.18);
    color: @wpe_text;
    border: 1px solid alpha(@wpe_accent, 0.38);
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 8.5pt;
    min-height: 0;
}}
button.wpe-filter-chip:hover {{
    background-color: alpha(@wpe_danger, 0.24);
    border-color: alpha(@wpe_danger, 0.55);
}}
button.wpe-clear-filters {{
    background-color: transparent;
    border: none;
    color: @wpe_accent_hover;
    font-size: 8.5pt;
    font-weight: 600;
    padding: 2px 8px;
    min-height: 0;
}}
button.wpe-clear-filters:hover {{
    background-color: alpha(@wpe_accent, 0.14);
}}

button.wpe-tab {{
    background-color: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    padding: 6px 12px;
}}
button.wpe-tab:checked {{
    border-bottom: 2px solid @wpe_accent;
    color: @wpe_accent_hover;
    background-color: transparent;
}}

/* Buscador protagonista */
entry.wpe-search-big {{
    font-size: 10.5pt;
    padding: 6px 12px;
    border-radius: 999px;
    min-height: 32px;
}}

/* Barra lateral de navegacion */
box.wpe-sidebar {{
    background-color: @wpe_surface;
    border-right: 1px solid @wpe_border;
}}
.wpe-nav-item {{
    box-shadow: none;
    background-image: none;
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 9px;
    padding: 7px 10px;
}}
.wpe-nav-item:checked {{
    background-color: alpha(@wpe_accent, 0.22);
    border-color: alpha(@wpe_accent, 0.35);
    color: @wpe_accent_hover;
}}
.wpe-nav-item:checked label {{
    font-weight: 600;
}}
.wpe-nav-item:hover {{ background-color: alpha(@wpe_accent, 0.11); }}
.wpe-nav-count {{
    background-color: @wpe_surface_alt;
    color: @wpe_text_dim;
    border-radius: 999px;
    padding: 1px 7px;
    font-size: 8pt;
    font-weight: 700;
}}
.wpe-nav-item:checked .wpe-nav-count {{
    background-color: alpha(@wpe_accent, 0.35);
    color: @wpe_text;
}}

/* Panel de detalle */
box.wpe-detail-panel {{
    background-color: @wpe_surface;
    border-left: 1px solid @wpe_border;
}}
.wpe-detail-accent-bar {{
    min-height: 4px;
    background-color: @wpe_accent;
}}
.wpe-detail-title {{ font-size: 12.5pt; font-weight: 700; }}
.wpe-detail-section-title {{
    color: @wpe_text_dim;
    font-weight: 700;
    font-size: 8pt;
    letter-spacing: 0.6px;
}}
button.wpe-tag-chip, .wpe-tag-chip {{
    background-color: @wpe_surface_alt;
    border: 1px solid @wpe_border;
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 8.3pt;
    min-height: 0;
}}
button.wpe-tag-chip:hover {{
    background-color: alpha(@wpe_accent, 0.24);
    border-color: alpha(@wpe_accent, 0.55);
}}
button.wpe-play-fab {{
    background-color: alpha(#0b0c12, 0.68);
    color: #ffffff;
    border: 1px solid alpha(#ffffff, 0.22);
    border-radius: 999px;
    padding: 10px;
    min-width: 0;
    min-height: 0;
}}
button.wpe-play-fab:hover {{
    background-color: @wpe_accent;
    border-color: alpha(#ffffff, 0.40);
}}

/* Estado vacio */
.wpe-empty-title {{
    font-size: 13pt;
    font-weight: 700;
}}
.wpe-empty-subtitle {{
    font-size: 9.5pt;
    color: @wpe_text_dim;
}}

/* Toast flotante */
.wpe-toast {{
    background-color: {toast_bg};
    color: #f3f5fc;
    border: 1px solid alpha(@wpe_accent, 0.45);
    border-radius: 999px;
    padding: 8px 16px;
    margin-bottom: 18px;
    box-shadow: 0 8px 26px alpha(#000000, 0.48);
}}
.wpe-toast label {{
    color: #f3f5fc;
    font-weight: 600;
    font-size: 9.5pt;
}}

/* Barra inferior discreta */
box.wpe-bottom-bar {{
    padding-top: 4px;
}}

/* Interruptores modernos (Gtk.Switch) */
switch {{
    background-color: @wpe_surface_alt;
    border: 1px solid @wpe_border_strong;
    border-radius: 999px;
    color: transparent;
    font-size: 0pt;
    min-width: 44px;
    min-height: 22px;
    transition: background-color 150ms ease, border-color 150ms ease;
}}
switch:checked {{
    background-color: @wpe_accent;
    border-color: @wpe_accent;
}}
switch slider {{
    background-color: #ffffff;
    border-radius: 999px;
    margin: 2px;
    min-width: 18px;
    min-height: 18px;
    box-shadow: 0 1px 4px alpha(#000000, 0.35);
}}

/* Tarjetas de seccion (Personalizar, Perfiles, Ahora en pantalla) */
.wpe-section-card {{
    background-color: @wpe_surface;
    border: 1px solid @wpe_border;
    border-radius: {r_panel}px;
    padding: 10px 12px;
}}
.wpe-now-playing {{
    background-color: @wpe_surface_alt;
    border: 1px solid @wpe_border_strong;
    border-radius: {r_panel}px;
    padding: 8px;
}}
.wpe-now-playing-title {{
    font-weight: 700;
    font-size: 9pt;
}}
.wpe-now-playing button {{
    padding: 4px 6px;
    min-height: 0;
    min-width: 0;
    border-radius: 7px;
}}

/* Barra flotante de seleccion multiple */
.wpe-selection-bar {{
    background-color: {toast_bg};
    color: #f3f5fc;
    border: 1px solid alpha(@wpe_accent, 0.50);
    border-radius: 999px;
    padding: 6px 12px;
    margin-bottom: 14px;
    box-shadow: 0 10px 28px alpha(#000000, 0.50);
}}
.wpe-selection-bar label {{
    color: #f3f5fc;
    font-weight: 700;
    font-size: 9.2pt;
}}
.wpe-selection-bar button {{
    background-color: alpha(#ffffff, 0.10);
    color: #ffffff;
    border: 1px solid alpha(#ffffff, 0.14);
    border-radius: 999px;
    padding: 4px 10px;
    font-size: 8.8pt;
    min-height: 0;
}}
.wpe-selection-bar button:hover {{
    background-color: alpha(@wpe_accent, 0.55);
    border-color: @wpe_accent;
}}
.wpe-selection-bar button.wpe-destructive {{
    background-color: alpha(@wpe_danger, 0.25);
    border-color: alpha(@wpe_danger, 0.45);
}}
.wpe-selection-bar button.wpe-destructive:hover {{
    background-color: @wpe_danger;
}}

/* Lista de perfiles visuales */
list.wpe-profile-list {{
    background-color: transparent;
}}
list.wpe-profile-list row {{
    background-color: @wpe_surface_alt;
    border: 1px solid @wpe_border;
    border-radius: {r_panel}px;
    padding: 8px 10px;
    margin: 4px 2px;
}}
list.wpe-profile-list row:hover {{
    border-color: alpha(@wpe_accent, 0.55);
}}
list.wpe-profile-list row:selected {{
    background-color: alpha(@wpe_accent, 0.22);
    border-color: @wpe_accent;
}}

/* Expander discreto (log de descargas Workshop) */
expander title {{
    color: @wpe_text_dim;
    font-size: 8.8pt;
    font-weight: 600;
    padding: 4px 2px;
}}
"""


APP_CSS = build_css(DEFAULT_THEME)
_CSS_PROVIDER = None


def apply_css(theme_name=DEFAULT_THEME, accent_hex=None, style_density="rounded"):
    """Aplica (o actualiza en vivo) el tema CSS global de la aplicación."""
    global _CSS_PROVIDER
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    if _CSS_PROVIDER is None:
        _CSS_PROVIDER = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            screen, _CSS_PROVIDER, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
    css = build_css(theme_name, accent_hex=accent_hex, style_density=style_density)
    _CSS_PROVIDER.load_from_data(css.encode("utf-8"))


def _rounded_rect_path(cr, x, y, w, h, radius):
    r = max(0.0, min(float(radius), w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


class RoundedImage(Gtk.DrawingArea):
    """Imagen dibujada con Cairo con esquinas redondeadas reales, recorte cover
    16:9, borde interior sutil y soporte opcional de animación GIF/WebP en hover."""

    def __init__(self, pixbuf=None, width=CARD_SIZE[0], height=CARD_SIZE[1], radius=10):
        super().__init__()
        self._pixbuf = pixbuf
        self._radius = radius
        self._vignette = False
        self._anim_path = None
        self._anim = None
        self._anim_iter = None
        self._anim_source_id = None
        self._anim_frame = None
        self.set_size_request(width, height)
        self.connect("draw", self._on_draw)
        self.connect("destroy", self._on_destroy)

    def set_from_pixbuf(self, pixbuf):
        self._pixbuf = pixbuf
        self.queue_draw()

    def get_pixbuf(self):
        return self._pixbuf

    def set_target_size(self, width, height):
        self.set_size_request(width, height)
        self.queue_draw()

    def set_vignette(self, enabled):
        if self._vignette != bool(enabled):
            self._vignette = bool(enabled)
            self.queue_draw()

    def set_animation_path(self, path):
        if path != self._anim_path:
            self.stop_animation()
            self._anim_path = path

    def start_animation(self):
        if self._anim_source_id is not None or not self._anim_path:
            return
        ext = os.path.splitext(self._anim_path)[1].lower()
        if ext not in (".gif", ".webp") or not os.path.isfile(self._anim_path):
            return
        try:
            anim = GdkPixbuf.PixbufAnimation.new_from_file(self._anim_path)
            if anim.is_static_image():
                return
            self._anim = anim
            self._anim_iter = anim.get_iter(None)
            self._anim_frame = self._anim_iter.get_pixbuf()
            delay = max(35, min(250, self._anim_iter.get_delay_time() or 80))
            self._anim_source_id = GLib.timeout_add(delay, self._step_animation)
            self.queue_draw()
        except Exception:
            self.stop_animation()

    def _step_animation(self):
        if self._anim_iter is None:
            self._anim_source_id = None
            return False
        try:
            self._anim_iter.advance(None)
            self._anim_frame = self._anim_iter.get_pixbuf()
            self.queue_draw()
            delay = max(35, min(250, self._anim_iter.get_delay_time() or 80))
            self._anim_source_id = GLib.timeout_add(delay, self._step_animation)
        except Exception:
            self._anim_source_id = None
        return False

    def stop_animation(self):
        if self._anim_source_id is not None:
            try:
                GLib.source_remove(self._anim_source_id)
            except Exception:
                pass
            self._anim_source_id = None
        self._anim = None
        self._anim_iter = None
        if self._anim_frame is not None:
            self._anim_frame = None
            self.queue_draw()

    def _on_destroy(self, _widget):
        self.stop_animation()

    def _on_draw(self, widget, cr):
        alloc = widget.get_allocation()
        w, h = alloc.width, alloc.height
        if w <= 1 or h <= 1:
            return False

        cr.save()
        _rounded_rect_path(cr, 0, 0, w, h, self._radius)
        cr.clip()

        pixbuf = self._anim_frame or self._pixbuf
        if pixbuf is not None:
            pw, ph = pixbuf.get_width(), pixbuf.get_height()
            if pw > 0 and ph > 0:
                scale = max(w / pw, h / ph)
                ox = (w - pw * scale) / 2.0
                oy = (h - ph * scale) / 2.0
                cr.save()
                cr.translate(ox, oy)
                cr.scale(scale, scale)
                Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_BILINEAR)
                cr.paint()
                cr.restore()
        else:
            cr.set_source_rgb(0.16, 0.17, 0.23)
            cr.paint()

        if self._vignette:
            grad = cairo.LinearGradient(0, h * 0.35, 0, h)
            grad.add_color_stop_rgba(0.0, 0.0, 0.0, 0.0, 0.0)
            grad.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.52)
            cr.set_source(grad)
            cr.paint()
        else:
            # Sutil sombreado inferior permanente para contraste de insignias
            grad = cairo.LinearGradient(0, h * 0.65, 0, h)
            grad.add_color_stop_rgba(0.0, 0.0, 0.0, 0.0, 0.0)
            grad.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.24)
            cr.set_source(grad)
            cr.paint()

        cr.restore()

        # Borde interior sutil alrededor del contorno redondeado
        cr.save()
        _rounded_rect_path(cr, 0.5, 0.5, w - 1.0, h - 1.0, self._radius)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.09)
        cr.set_line_width(1.0)
        cr.stroke()
        cr.restore()
        return False


class ToastOverlay(Gtk.Overlay):
    """Envoltorio con notificación flotante inferior (estilo toast) con cierre automático."""

    def __init__(self, child):
        super().__init__()
        self.add(child)
        self._timeout_id = None

        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.revealer.set_transition_duration(200)
        self.revealer.set_halign(Gtk.Align.CENTER)
        self.revealer.set_valign(Gtk.Align.END)
        self.revealer.set_reveal_child(False)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.get_style_context().add_class("wpe-toast")
        self._icon = Gtk.Image.new_from_icon_name("emblem-ok-symbolic", Gtk.IconSize.BUTTON)
        self._label = Gtk.Label()
        self._label.set_ellipsize(Pango.EllipsizeMode.END)
        self._label.set_max_width_chars(62)
        box.pack_start(self._icon, False, False, 0)
        box.pack_start(self._label, False, False, 0)
        self.revealer.add(box)
        self.add_overlay(self.revealer)
        self.set_overlay_pass_through(self.revealer, True)
        self.connect("destroy", self._on_destroy)

    def show_toast(self, message, icon_name="emblem-ok-symbolic", duration_ms=2600):
        if self._timeout_id is not None:
            try:
                GLib.source_remove(self._timeout_id)
            except Exception:
                pass
            self._timeout_id = None
        self._icon.set_from_icon_name(icon_name, Gtk.IconSize.BUTTON)
        self._label.set_text(message)
        self.revealer.set_reveal_child(True)
        self._timeout_id = GLib.timeout_add(duration_ms, self._hide_toast)

    def _hide_toast(self):
        self._timeout_id = None
        self.revealer.set_reveal_child(False)
        return False

    def _on_destroy(self, _widget):
        if self._timeout_id is not None:
            try:
                GLib.source_remove(self._timeout_id)
            except Exception:
                pass
            self._timeout_id = None


def labeled_frame(title):
    frame = Gtk.Frame()
    label = Gtk.Label()
    label.set_markup(f"<b>{GLib.markup_escape_text(title)}</b>")
    label.get_style_context().add_class("wpe-frame-title")
    frame.set_label_widget(label)
    frame.set_shadow_type(Gtk.ShadowType.ETCHED_IN)
    return frame


def open_in_steam(wid):
    try:
        subprocess.Popen(["xdg-open", f"steam://url/CommunityFilePage/{wid}"])
    except Exception:
        subprocess.Popen(["xdg-open", f"https://steamcommunity.com/sharedfiles/filedetails/?id={wid}"])


def open_workshop_browse(search_text=""):
    """Abre la pagina de busqueda del Workshop de Wallpaper Engine directamente en
    Steam (o en el navegador si Steam no esta disponible), sin pasar por la Steam
    Web API ni por steamcmd."""
    url = f"https://steamcommunity.com/app/{APPID}/workshop/"
    if search_text:
        url += "?browsesort=textsearch&section=readytouseitems&searchtext=" + urllib.parse.quote(search_text)
    try:
        subprocess.Popen(["xdg-open", "steam://openurl/" + url])
    except Exception:
        subprocess.Popen(["xdg-open", url])


def icon_button(label, icon_name):
    btn = Gtk.Button.new_with_label(label)
    btn.set_image(Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON))
    btn.set_always_show_image(True)
    return btn


def chip_button(label):
    btn = Gtk.ToggleButton(label=label)
    btn.get_style_context().add_class("wpe-chip")
    return btn


def make_tab_group(labels):
    """Fila de botones tipo 'pestana' con seleccion exclusiva (radio buttons sin
    el circulo indicador). Devuelve (widget_fila, {etiqueta: boton})."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
    buttons = {}
    first = None
    for label in labels:
        btn = (
            Gtk.RadioButton.new_with_label_from_widget(first, label)
            if first else Gtk.RadioButton.new_with_label(None, label)
        )
        if first is None:
            first = btn
        btn.set_mode(False)
        btn.get_style_context().add_class("wpe-tab")
        box.pack_start(btn, False, False, 0)
        buttons[label] = btn
    return box, buttons


class WallpaperCard(Gtk.EventBox):
    """Tarjeta de wallpaper para la cuadrícula: portada redondeada con Cairo
    (animada en hover si el preview es GIF/WebP), badges semánticos limpios,
    controles discretos en reposo y barra de acciones rápidas en hover."""

    def __init__(self, wid, title, subtitle, pixbuf, favorite=False, badge=None,
                 assigned=False, kind=None, preview_path=None, card_size=None,
                 assigned_label=None, showcase=False):
        super().__init__()
        self.wid = wid
        self.on_assign = None
        self.on_preview = None
        self.on_live_preview = None
        self.on_toggle_favorite = None
        self.on_context_menu = None
        self._hovered = False
        self._showcase = bool(showcase)
        self._applying = False
        self._badge_text = None
        self._card_w, self._card_h = card_size or CARD_SIZE

        self.set_visible_window(False)
        self.add_events(
            Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK
            | Gdk.EventMask.BUTTON_PRESS_MASK
        )

        card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add(card_box)

        # --- Overlay SOLO sobre la miniatura redondeada ---
        image_overlay = Gtk.Overlay()
        self.image = RoundedImage(pixbuf, width=self._card_w, height=self._card_h, radius=10)
        if preview_path:
            self.image.set_animation_path(preview_path)
        image_overlay.add(self.image)

        # Píldora de fondo activo (arriba izquierda)
        self.assigned_pill = Gtk.Label(label=assigned_label or "Activo")
        self.assigned_pill.get_style_context().add_class("wpe-active-pill")
        self.assigned_pill.set_halign(Gtk.Align.START)
        self.assigned_pill.set_valign(Gtk.Align.START)
        self.assigned_pill.set_no_show_all(True)
        image_overlay.add_overlay(self.assigned_pill)

        # Píldora de carga "Aplicando…" con spinner (arriba izquierda)
        self.applying_pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self.applying_pill.get_style_context().add_class("wpe-applying-pill")
        self.applying_pill.set_halign(Gtk.Align.START)
        self.applying_pill.set_valign(Gtk.Align.START)
        self._applying_spinner = Gtk.Spinner()
        self._applying_spinner.set_size_request(13, 13)
        self._applying_spinner.show()
        applying_lbl = Gtk.Label(label="Aplicando…")
        applying_lbl.show()
        self.applying_pill.pack_start(self._applying_spinner, False, False, 0)
        self.applying_pill.pack_start(applying_lbl, False, False, 0)
        self.applying_pill.set_no_show_all(True)
        image_overlay.add_overlay(self.applying_pill)

        # Título superpuesto inferior (visible en modo Escaparate al hacer hover)
        self.overlay_title_label = Gtk.Label(label=title)
        self.overlay_title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.overlay_title_label.set_max_width_chars(1)
        self.overlay_title_label.set_halign(Gtk.Align.FILL)
        self.overlay_title_label.set_xalign(0)
        self.overlay_title_label.set_valign(Gtk.Align.END)
        self.overlay_title_label.get_style_context().add_class("wpe-overlay-title")
        self.overlay_title_label.set_no_show_all(True)
        image_overlay.add_overlay(self.overlay_title_label)

        # Píldora de tipo (Scene/Video/Web) arriba izquierda cuando no está asignado
        self.type_label = Gtk.Label()
        self.type_label.set_halign(Gtk.Align.START)
        self.type_label.set_valign(Gtk.Align.START)
        self.type_label.get_style_context().add_class("wpe-type-pill")
        self.type_label.set_no_show_all(True)
        image_overlay.add_overlay(self.type_label)
        self._kind = None

        # Badge de estado/compatibilidad/oculto (abajo izquierda)
        self.badge_label = Gtk.Label()
        self.badge_label.set_halign(Gtk.Align.START)
        self.badge_label.set_valign(Gtk.Align.END)
        self.badge_label.get_style_context().add_class("wpe-badge")
        self.badge_label.set_no_show_all(True)
        image_overlay.add_overlay(self.badge_label)

        # Favorito (arriba derecha: visible siempre si es favorito, si no solo en hover)
        self.heart_btn = Gtk.ToggleButton()
        self.heart_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.heart_btn.get_style_context().add_class("wpe-heart")
        self.heart_btn.set_halign(Gtk.Align.END)
        self.heart_btn.set_valign(Gtk.Align.START)
        self.heart_btn.set_active(favorite)
        self.heart_btn.set_no_show_all(True)
        self._update_heart_icon()
        self.heart_btn.connect("toggled", self._on_heart_toggled)
        image_overlay.add_overlay(self.heart_btn)

        # Botón de menú contextual (abajo derecha: visible solo en hover)
        self.menu_btn = Gtk.Button()
        self.menu_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.menu_btn.get_style_context().add_class("wpe-card-menu")
        menu_img = Gtk.Image.new_from_icon_name("view-more-symbolic", Gtk.IconSize.BUTTON)
        menu_img.show()
        self.menu_btn.set_image(menu_img)
        self.menu_btn.set_halign(Gtk.Align.END)
        self.menu_btn.set_valign(Gtk.Align.END)
        self.menu_btn.set_no_show_all(True)
        self.menu_btn.connect("clicked", self._on_menu_clicked)
        image_overlay.add_overlay(self.menu_btn)

        # Barra flotante central en hover
        self.hover_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.hover_bar.set_halign(Gtk.Align.CENTER)
        self.hover_bar.set_valign(Gtk.Align.CENTER)
        self.hover_bar.get_style_context().add_class("wpe-hover-bar")

        preview_btn = Gtk.Button()
        preview_btn.set_image(Gtk.Image.new_from_icon_name("view-fullscreen-symbolic", Gtk.IconSize.BUTTON))
        preview_btn.set_tooltip_text("Vista previa")
        preview_btn.connect("clicked", lambda *_: self.on_preview and self.on_preview(self.wid))
        preview_btn.show_all()
        self.hover_bar.pack_start(preview_btn, False, False, 0)

        self._live_btn = Gtk.Button()
        self._live_btn.set_image(Gtk.Image.new_from_icon_name("media-playback-start-symbolic", Gtk.IconSize.BUTTON))
        self._live_btn.set_tooltip_text("Probar en ventana")
        self._live_btn.connect("clicked", lambda *_: self.on_live_preview and self.on_live_preview(self.wid))
        self._live_btn.set_no_show_all(True)
        self.hover_bar.pack_start(self._live_btn, False, False, 0)

        assign_btn = Gtk.Button()
        assign_btn.set_image(Gtk.Image.new_from_icon_name("emblem-ok-symbolic", Gtk.IconSize.BUTTON))
        assign_btn.set_tooltip_text("Asignar a la pantalla seleccionada")
        assign_btn.connect("clicked", lambda *_: self.on_assign and self.on_assign(self.wid))
        assign_btn.show_all()
        self.hover_bar.pack_start(assign_btn, False, False, 0)

        self.hover_bar.set_no_show_all(True)
        self.hover_bar.hide()
        image_overlay.add_overlay(self.hover_bar)

        card_box.pack_start(image_overlay, False, False, 0)

        # --- Titulo y subtitulo, debajo de la imagen ---
        self.title_label = Gtk.Label(label=title)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_max_width_chars(1)
        self.title_label.set_halign(Gtk.Align.FILL)
        self.title_label.set_xalign(0)
        self.title_label.set_line_wrap(True)
        self.title_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.title_label.set_lines(2)
        self.title_label.set_size_request(-1, 38)
        self.title_label.set_tooltip_text(title)
        self.title_label.get_style_context().add_class("wpe-card-title")
        self.title_label.set_no_show_all(True)
        card_box.pack_start(self.title_label, False, False, 0)

        self.subtitle_label = Gtk.Label(label=subtitle)
        self.subtitle_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.subtitle_label.set_max_width_chars(1)
        self.subtitle_label.set_halign(Gtk.Align.FILL)
        self.subtitle_label.set_xalign(0)
        self.subtitle_label.get_style_context().add_class("dim-label")
        self.subtitle_label.get_style_context().add_class("wpe-card-subtitle")
        self.subtitle_label.set_no_show_all(True)
        card_box.pack_start(self.subtitle_label, False, False, 0)

        self._assigned = False
        self.set_kind(kind)
        self.set_badge(badge)
        self.set_assigned(assigned, label=assigned_label)
        self.set_showcase_mode(self._showcase)
        self._update_overlay_visibility()

        self.connect("enter-notify-event", self._on_enter)
        self.connect("leave-notify-event", self._on_leave)
        self.connect("button-press-event", self._on_button_press)
        self.connect("destroy", lambda *_: self._applying_spinner.stop())

    def _update_overlay_visibility(self):
        self.hover_bar.set_visible(self._hovered)
        if self._hovered:
            if self.on_live_preview is not None:
                self._live_btn.show()
                if self._live_btn.get_image():
                    self._live_btn.get_image().show()
            else:
                self._live_btn.hide()
            self.hover_bar.show()
        self.menu_btn.set_visible(self._hovered)
        if self._hovered and self.menu_btn.get_image():
            self.menu_btn.get_image().show()
        show_heart = self._hovered or self.heart_btn.get_active()
        self.heart_btn.set_visible(show_heart)
        if show_heart and self.heart_btn.get_image():
            self.heart_btn.get_image().show()
        self.applying_pill.set_visible(self._applying)
        self.assigned_pill.set_visible(self._assigned and not self._applying)
        self.type_label.set_visible(bool(self._kind) and not self._assigned and not self._applying)
        show_overlay_title = self._showcase and self._hovered
        self.overlay_title_label.set_visible(show_overlay_title)
        self.badge_label.set_visible(bool(self._badge_text) and not show_overlay_title)
        self.image.set_vignette(self._hovered)

    def set_showcase_mode(self, enabled):
        self._showcase = bool(enabled)
        self.title_label.set_visible(not self._showcase)
        self.subtitle_label.set_visible(not self._showcase)
        self._update_overlay_visibility()

    def set_applying(self, active):
        self._applying = bool(active)
        if self._applying:
            self._applying_spinner.start()
        else:
            self._applying_spinner.stop()
        self._update_overlay_visibility()

    def _on_enter(self, widget, event):
        if not self._hovered:
            self._hovered = True
            self._update_overlay_visibility()
            self.image.start_animation()
        return False

    def _on_leave(self, widget, event):
        if event.detail == Gdk.NotifyType.INFERIOR:
            return False
        if self._hovered:
            self._hovered = False
            self._update_overlay_visibility()
            self.image.stop_animation()
        return False

    def _on_button_press(self, widget, event):
        if event.type == Gdk.EventType._2BUTTON_PRESS:
            if self.on_assign:
                self.on_assign(self.wid)
            return True
        if event.button == 3:
            if self.on_context_menu:
                self.on_context_menu(self, event, self.wid)
            return True
        return False

    def _on_menu_clicked(self, button):
        if self.on_context_menu:
            self.on_context_menu(self, None, self.wid)

    def _on_heart_toggled(self, btn):
        self._update_heart_icon()
        self._update_overlay_visibility()
        if self.on_toggle_favorite:
            self.on_toggle_favorite(self.wid, btn.get_active())

    def _update_heart_icon(self):
        icon = "starred-symbolic" if self.heart_btn.get_active() else "non-starred-symbolic"
        img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON)
        img.show()
        self.heart_btn.set_image(img)

    def set_pixbuf(self, pixbuf):
        self.image.set_from_pixbuf(pixbuf)

    def set_preview_path(self, path):
        self.image.set_animation_path(path)

    def set_card_size(self, width, height):
        self._card_w, self._card_h = width, height
        self.image.set_target_size(width, height)

    def set_kind(self, kind):
        ctx = self.type_label.get_style_context()
        for cls in ("wpe-type-scene", "wpe-type-video", "wpe-type-web"):
            ctx.remove_class(cls)
        if kind in ("Scene", "Video", "Web"):
            self._kind = kind
            self.type_label.set_text(kind)
            ctx.add_class(f"wpe-type-{kind.lower()}")
        else:
            self._kind = None
        self._update_overlay_visibility()

    def set_badge(self, text):
        ctx = self.badge_label.get_style_context()
        for cls in ("wpe-badge-bad", "wpe-badge-warn", "wpe-badge-ok"):
            ctx.remove_class(cls)
        self._badge_text = text or None
        if text:
            low = text.lower()
            if any(k in low for k in ("falla", "fallo", "error", "⚠")):
                ctx.add_class("wpe-badge-bad")
            elif any(k in low for k in ("aviso", "oculto", "bloqueado", "web desactivado", "🔒")):
                ctx.add_class("wpe-badge-warn")
            elif any(k in low for k in ("funciona", "ya la tienes", "ok", "reparado", "✓")):
                ctx.add_class("wpe-badge-ok")
            self.badge_label.set_text(text)
        self._update_overlay_visibility()

    def set_assigned(self, value, label=None):
        self._assigned = bool(value)
        if label:
            self.assigned_pill.set_text(label)
        self._update_overlay_visibility()

    def set_favorite(self, value):
        self.heart_btn.set_active(value)
        self._update_overlay_visibility()


class CheckListButton(Gtk.MenuButton):
    """Boton desplegable con checkboxes para elegir varias opciones a la vez."""

    def __init__(self, title, options, on_change=None, initially_checked=None):
        super().__init__()
        self.title = title
        self.on_change = on_change
        self.checks = {}

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.box.set_border_width(8)
        popover = Gtk.Popover()
        popover.add(self.box)
        self.set_popover(popover)

        self.set_options(options, checked=initially_checked)

    def set_options(self, options, checked=None):
        preserve = set(checked) if checked is not None else set(self.get_selected())
        for child in list(self.box.get_children()):
            self.box.remove(child)
        self.checks = {}
        for opt in options:
            cb = Gtk.CheckButton(label=opt)
            cb.set_active(opt in preserve)
            cb.connect("toggled", self._on_toggled)
            self.box.pack_start(cb, False, False, 0)
            self.checks[opt] = cb
        self.box.show_all()
        self._update_label()

    def _on_toggled(self, cb):
        self._update_label()
        if self.on_change:
            self.on_change()

    def _update_label(self):
        selected = self.get_selected()
        if not selected:
            text = f"{self.title}: Todas"
        elif len(selected) <= 2:
            text = f"{self.title}: {', '.join(selected)}"
        else:
            text = f"{self.title}: {len(selected)} seleccionadas"
        self.set_label(text)

    def get_selected(self):
        return [opt for opt, cb in self.checks.items() if cb.get_active()]
