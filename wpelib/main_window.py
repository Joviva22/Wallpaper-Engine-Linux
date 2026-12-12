"""Ventana principal: sidebar de navegacion (biblioteca/favoritos/recientes/
animados/ocultos/workshop + monitores), cuadricula de tarjetas de wallpapers
locales con filtros combinables, y panel de detalle a la derecha con la
informacion del wallpaper seleccionado."""
import datetime
import os
import random
import subprocess
import threading

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GdkPixbuf, GLib, Gdk, Pango

from .config import (
    atomic_write_json, load_json, CONF_DIR, CURRENT_FILE, DEFAULT_ID, monitor_changes,
    web_wallpapers_allowed, set_web_wallpapers_allowed,
    load_wallpapers, detect_monitors, load_current_assignments, load_hidden_ids,
    save_hidden_ids, load_favorite_ids, save_favorite_ids, load_recent_ids, record_recent,
    load_known_bad, load_playlists, save_playlists, load_ui_state, save_ui_state,
    unsubscribe_workshop_item, build_thumb, SORT_OPTIONS, SORT_REVERSE, APPLY_SCRIPT,
    CACHE_DIR, STEAM_LIB, load_scaling, save_scaling, SCALING_MODES, DEFAULT_SCALING,
    KNOWN_BAD_FILE,
    load_audio, save_audio, DEFAULT_VOLUME,
    load_speed, save_speed, SPEED_OPTIONS, DEFAULT_SPEED, engine_supports_speed,
    load_fps, set_fps, FPS_OPTIONS,
    has_hidden_password,
)
from .ui import (
    icon_button, open_in_steam, apply_css, WallpaperCard, CARD_SIZE, CARD_SIZES,
    DEFAULT_CARD_SIZE_KEY, THEME_PRESETS, DEFAULT_THEME, RoundedImage, ToastOverlay,
    extract_dominant_color, COLOR_BUCKETS, COLOR_BUCKET_LABELS, classify_dominant_color,
)
from .workshop_window import WorkshopBrowserWindow
from .playlist_window import PlaylistWindow
from .properties_window import PropertiesDialog
from .stage_window import StageCharactersWindow
from . import compat, dialogs, fullscreen_pause
from .nav_widgets import FiltersMenuButton, make_nav_button, make_nav_radio
from .live_preview import LivePreview, PREVIEW_SECONDS
from .repair import attempt_repair, attempt_repair_all

TABS = ["Todos", "Favoritos", "Recientes", "Animados", "Ocultos"]
SCALING_LABELS = {
    "fill": "Rellenar (recorta)",
    "fit": "Ajustar (sin recortar)",
    "stretch": "Estirar",
    "default": "Por defecto de la escena",
}
TAB_LABELS = {
    "Todos": "Biblioteca", "Favoritos": "Favoritos", "Recientes": "Recientes",
    "Animados": "Animados", "Ocultos": "Ocultos",
}
TAB_ICONS = {
    "Todos": "image-x-generic-symbolic", "Favoritos": "starred-symbolic",
    "Recientes": "document-open-recent-symbolic", "Animados": "media-playback-start-symbolic",
    "Ocultos": "view-conceal-symbolic",
}


class PickerWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="Elegir Fondo")
        self.set_default_size(1420, 880)

        self.monitors = detect_monitors() or ["DP-2"]
        self.assignments = load_current_assignments(self.monitors)
        self.scaling = load_scaling()
        self.audio = load_audio()
        self.speed = load_speed()

        ui_state = load_ui_state()
        self.theme_name = ui_state.get("theme") if ui_state.get("theme") in THEME_PRESETS else DEFAULT_THEME
        self.accent_mode = (
            ui_state.get("accent_mode")
            if ui_state.get("accent_mode") in ("preset", "auto", "custom") else "preset"
        )
        self.custom_accent = ui_state.get("custom_accent") if isinstance(ui_state.get("custom_accent"), str) else "#7c6cf0"
        self.style_density = ui_state.get("style_density") if ui_state.get("style_density") in ("rounded", "compact") else "rounded"
        self.card_size_key = ui_state.get("card_size") if ui_state.get("card_size") in CARD_SIZES else DEFAULT_CARD_SIZE_KEY
        self.showcase_mode = bool(ui_state.get("showcase_mode", False))
        self.selected_color = None
        self.color_buckets = {}
        self._applying_by_monitor = {}
        self._applying_timeouts = {}
        self.target_monitor = ui_state.get("target_monitor") if ui_state.get("target_monitor") in self.monitors else self.monitors[0]
        self.current_tab = ui_state.get("tab") if ui_state.get("tab") in TABS else "Todos"
        # Si se cerro la app estando en "Ocultos" y hay contraseña configurada, no
        # restaurar directamente ahi al reabrir — seria una forma trivial de saltarse
        # la contraseña sin mas que cerrar y volver a abrir la ventana.
        if self.current_tab == "Ocultos" and has_hidden_password():
            self.current_tab = "Todos"

        self.all_items = []
        self.items_by_id = {}
        self.cards = {}
        self.hidden_ids = load_hidden_ids()
        self.favorite_ids = load_favorite_ids()
        self.recent_ids = load_recent_ids()
        self.known_bad = load_known_bad()
        self.compat_history = {}
        self.workshop_window = None
        self.playlist_window = None
        self._detail_wid = None
        self._detail_accent_provider = Gtk.CssProvider()
        self.placeholder_pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, *CARD_SIZE)
        self.placeholder_pixbuf.fill(0x262836ff)

        # Cabecera moderna integrada (HeaderBar)
        self.headerbar = self._build_headerbar(ui_state)
        self.set_titlebar(self.headerbar)

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.toast_overlay = ToastOverlay(root)
        self.add(self.toast_overlay)

        root.pack_start(self._build_sidebar(), False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.set_border_width(12)
        root.pack_start(content, True, True, 0)

        # Fila compacta de monitores (solo visible si hay >1 monitor) + filtro de color + chips activos
        self.monitor_strip = self._build_monitor_row()
        content.pack_start(self.monitor_strip, False, False, 0)

        content.pack_start(self._build_color_filter_bar(), False, False, 0)

        self.active_filters_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.active_filters_box.set_no_show_all(True)
        content.pack_start(self.active_filters_box, False, False, 0)

        self.flowbox = Gtk.FlowBox()
        self.flowbox.set_valign(Gtk.Align.START)
        self.flowbox.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.flowbox.set_activate_on_single_click(False)
        spacing = 8 if self.showcase_mode else 12
        self.flowbox.set_row_spacing(spacing)
        self.flowbox.set_column_spacing(spacing)
        self.flowbox.set_homogeneous(True)
        self.flowbox.set_filter_func(self._filter_func)
        self.flowbox.set_sort_func(self._sort_func)
        self.flowbox.set_min_children_per_line(1)
        self.flowbox.set_max_children_per_line(30)
        self.flowbox.connect("selected-children-changed", self.on_selection_changed)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_shadow_type(Gtk.ShadowType.IN)
        scrolled.add(self.flowbox)

        self.grid_stack = Gtk.Stack()
        self.grid_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.grid_stack.set_transition_duration(150)
        self.grid_stack.add_named(scrolled, "grid")
        self.grid_stack.add_named(self._build_empty_state(), "empty")

        grid_overlay = Gtk.Overlay()
        grid_overlay.add(self.grid_stack)
        self.selection_bar_revealer = self._build_selection_bar()
        grid_overlay.add_overlay(self.selection_bar_revealer)
        content.pack_start(grid_overlay, True, True, 0)

        content.pack_start(self._build_bottom_bar(), False, False, 0)

        self.detail_revealer = Gtk.Revealer()
        self.detail_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_LEFT)
        self.detail_revealer.set_transition_duration(180)
        self.detail_revealer.add(self._build_detail_panel())
        root.pack_start(self.detail_revealer, False, False, 0)

        self.connect("key-press-event", self.on_key_press)
        self.connect("destroy", self.on_destroy)

        self._apply_current_theme()

        self._apply_seen = {mon: load_json(os.path.join(CONF_DIR, f"status_{mon}.json"), {}).get("token")
                            for mon in self.monitors}
        self.live_preview = LivePreview()
        self._apply_poll = GLib.timeout_add(1000, self._poll_apply_status)
        self._monitor_poll = GLib.timeout_add_seconds(3, self._poll_monitors)
        GLib.idle_add(self.populate)

    # -- Construccion de la interfaz ------------------------------------------

    def _build_headerbar(self, ui_state):
        hb = Gtk.HeaderBar()
        hb.set_show_close_button(True)
        hb.get_style_context().add_class("wpe-headerbar")

        brand = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        brand_title = Gtk.Label(label="Elegir Fondo", xalign=0)
        brand_title.get_style_context().add_class("title")
        self.header_subtitle = Gtk.Label(label="Cargando biblioteca...", xalign=0)
        self.header_subtitle.get_style_context().add_class("subtitle")
        brand.pack_start(brand_title, False, False, 0)
        brand.pack_start(self.header_subtitle, False, False, 0)
        hb.pack_start(brand)

        # Buscador protagonista centrado
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Buscar wallpapers... (Ctrl+F)")
        self.search_entry.get_style_context().add_class("wpe-search-big")
        self.search_entry.set_size_request(330, -1)
        self.search_entry.connect("search-changed", self.on_filters_changed)
        hb.set_custom_title(self.search_entry)

        # Controles a la derecha: Reproducción, Escaparate, Tamaño S/M/L, Orden, Filtros, Aleatorio
        playback_btn = self._build_playback_button()
        hb.pack_end(playback_btn)

        self.showcase_btn = Gtk.ToggleButton()
        self.showcase_btn.set_image(Gtk.Image.new_from_icon_name("view-grid-symbolic", Gtk.IconSize.BUTTON))
        self.showcase_btn.get_style_context().add_class("wpe-showcase-btn")
        self.showcase_btn.set_tooltip_text("Modo escaparate (solo portadas; el título aparece al pasar el ratón)")
        self.showcase_btn.set_active(self.showcase_mode)
        self.showcase_btn.connect("toggled", self.on_showcase_toggled)
        hb.pack_end(self.showcase_btn)

        zoom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        zoom_box.get_style_context().add_class("linked")
        self.zoom_buttons = {}
        first_z = None
        for key in ("S", "M", "L"):
            zbtn = (Gtk.RadioButton.new_with_label_from_widget(first_z, key)
                    if first_z else Gtk.RadioButton.new_with_label(None, key))
            if first_z is None:
                first_z = zbtn
            zbtn.set_mode(False)
            zbtn.get_style_context().add_class("wpe-zoom-btn")
            zbtn.set_tooltip_text({"S": "Tarjetas compactas", "M": "Tarjetas medianas", "L": "Tarjetas grandes"}[key])
            zbtn.set_active(key == self.card_size_key)
            zbtn.connect("toggled", self.on_card_size_toggled, key)
            zoom_box.pack_start(zbtn, False, False, 0)
            self.zoom_buttons[key] = zbtn
        hb.pack_end(zoom_box)

        self.sort_combo = Gtk.ComboBoxText()
        for option in SORT_OPTIONS:
            self.sort_combo.append_text(option)
        saved_sort = ui_state.get("sort")
        sort_options_list = list(SORT_OPTIONS.keys())
        self.sort_combo.set_active(sort_options_list.index(saved_sort) if saved_sort in sort_options_list else 0)
        self.sort_combo.connect("changed", self.on_sort_changed)
        hb.pack_end(self.sort_combo)

        self.filters_btn = FiltersMenuButton(
            [], ["Everyone", "Questionable", "Mature", "Desconocido"],
            on_change=self.on_filters_changed,
            initial_ratings=ui_state.get("ratings", ["Everyone"]),
            type_options=["Scene", "Video", "Web"],
            initial_types=ui_state.get("types", []),
        )
        hb.pack_end(self.filters_btn)

        self.random_header_btn = Gtk.Button()
        self.random_header_btn.set_image(
            Gtk.Image.new_from_icon_name("media-playlist-shuffle-symbolic", Gtk.IconSize.BUTTON)
        )
        self.random_header_btn.set_tooltip_text("Sorpréndeme: aplicar un fondo aleatorio de la vista actual")
        self.random_header_btn.connect("clicked", self.on_random_clicked)
        hb.pack_end(self.random_header_btn)

        return hb

    def _build_color_filter_bar(self):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        lbl = Gtk.Label(label="COLOR", xalign=0)
        lbl.get_style_context().add_class("wpe-detail-section-title")
        row.pack_start(lbl, False, False, 2)

        self.color_buttons = {}
        self._suppress_color_toggle = False
        for key, name, _hex in COLOR_BUCKETS:
            btn = Gtk.ToggleButton()
            btn.set_tooltip_text(f"Filtrar por tono {name.lower()}")
            ctx = btn.get_style_context()
            ctx.add_class("wpe-color-dot")
            ctx.add_class(f"wpe-color-dot-{key}")
            btn.connect("toggled", self.on_color_filter_toggled, key)
            row.pack_start(btn, False, False, 0)
            self.color_buttons[key] = btn

        return row

    def _build_playback_button(self):
        playback_btn = Gtk.MenuButton()
        pb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        pb_box.pack_start(Gtk.Image.new_from_icon_name("preferences-desktop-display-symbolic", Gtk.IconSize.BUTTON), False, False, 0)
        pb_box.pack_start(Gtk.Label(label="Reproducción"), False, False, 0)
        playback_btn.add(pb_box)
        playback_btn.set_tooltip_text("Escalado, audio, velocidad y FPS del monitor activo")

        popover = Gtk.Popover()
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        controls.set_border_width(14)
        popover.add(controls)
        playback_btn.set_popover(popover)
        popover.set_relative_to(playback_btn)

        controls.pack_start(Gtk.Label(label="Escalado:", xalign=0), False, False, 0)
        self.scaling_combo = Gtk.ComboBoxText()
        for mode in SCALING_MODES:
            self.scaling_combo.append_text(SCALING_LABELS.get(mode, mode))
        current_mode = self.scaling.get(self.target_monitor, DEFAULT_SCALING)
        self.scaling_combo.set_active(SCALING_MODES.index(current_mode) if current_mode in SCALING_MODES else 0)
        self.scaling_combo.connect("changed", self.on_scaling_changed)
        controls.pack_start(self.scaling_combo, False, False, 0)

        controls.pack_start(Gtk.Label(label="Audio:", xalign=0), False, False, 0)
        audio_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.audio_toggle = Gtk.ToggleButton()
        self.audio_toggle.set_relief(Gtk.ReliefStyle.NONE)
        self.audio_toggle.connect("toggled", self.on_audio_toggled)
        audio_row.pack_start(self.audio_toggle, False, False, 0)

        self.volume_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL)
        self.volume_scale.set_range(0, 100)
        self.volume_scale.set_draw_value(False)
        self.volume_scale.set_size_request(130, -1)
        self.volume_scale.set_tooltip_text("Volumen")
        self.volume_scale.connect("value-changed", self.on_volume_changed)
        self.volume_scale.connect("button-release-event", self.on_volume_release)
        audio_row.pack_start(self.volume_scale, True, True, 0)
        controls.pack_start(audio_row, False, False, 0)

        audio_conf = self.audio.get(self.target_monitor, {})
        self.audio_toggle.handler_block_by_func(self.on_audio_toggled)
        self.audio_toggle.set_active(not audio_conf.get("muted", True))
        self.audio_toggle.handler_unblock_by_func(self.on_audio_toggled)
        self.volume_scale.set_value(audio_conf.get("volume", DEFAULT_VOLUME))
        self._sync_audio_widgets()

        controls.pack_start(Gtk.Label(label="Velocidad:", xalign=0), False, False, 0)
        self.speed_combo = Gtk.ComboBoxText()
        for s in SPEED_OPTIONS:
            self.speed_combo.append_text(f"{s:g}x")
        current_speed = self.speed.get(self.target_monitor, DEFAULT_SPEED)
        idx = SPEED_OPTIONS.index(current_speed) if current_speed in SPEED_OPTIONS else 0
        self.speed_combo.set_active(idx)
        self.speed_combo.set_tooltip_text("Velocidad de reproducción de escenas y vídeos (requiere el motor parcheado)")
        self.speed_combo.connect("changed", self.on_speed_changed)
        if not engine_supports_speed():
            self.speed_combo.set_sensitive(False)
            self.speed_combo.set_tooltip_text(
                "Tu version de linux-wallpaperengine no soporta --speed (requiere un motor parcheado)")
        controls.pack_start(self.speed_combo, False, False, 0)

        controls.pack_start(Gtk.Label(label="Fotogramas por segundo (todas las pantallas):", xalign=0), False, False, 0)
        self.fps_combo = Gtk.ComboBoxText()
        for fps in FPS_OPTIONS:
            self.fps_combo.append(str(fps), f"{fps} fps")
        self.fps_combo.set_active_id(str(load_fps()))
        self.fps_combo.set_tooltip_text("Menos fps gasta menos batería y GPU. Se aplica al lanzar cada wallpaper.")
        self.fps_combo.connect("changed", lambda c: set_fps(int(c.get_active_id())) if c.get_active_id() else None)
        controls.pack_start(self.fps_combo, False, False, 0)

        controls.show_all()
        return playback_btn

    def _build_empty_state(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_halign(Gtk.Align.CENTER)
        outer.set_valign(Gtk.Align.CENTER)
        outer.set_border_width(24)

        self.empty_icon = Gtk.Image.new_from_icon_name("system-search-symbolic", Gtk.IconSize.DIALOG)
        self.empty_icon.set_opacity(0.45)
        outer.pack_start(self.empty_icon, False, False, 0)

        self.empty_title = Gtk.Label(label="Sin resultados")
        self.empty_title.get_style_context().add_class("wpe-empty-title")
        outer.pack_start(self.empty_title, False, False, 0)

        self.empty_subtitle = Gtk.Label(label="Prueba cambiando el texto de búsqueda o limpiando los filtros.")
        self.empty_subtitle.get_style_context().add_class("wpe-empty-subtitle")
        self.empty_subtitle.set_line_wrap(True)
        outer.pack_start(self.empty_subtitle, False, False, 0)

        self.empty_clear_btn = icon_button("Limpiar filtros", "edit-clear-symbolic")
        self.empty_clear_btn.get_style_context().add_class("suggested-action")
        self.empty_clear_btn.set_halign(Gtk.Align.CENTER)
        self.empty_clear_btn.connect("clicked", lambda *_: self._clear_all_filters())
        outer.pack_start(self.empty_clear_btn, False, False, 6)
        return outer

    def _build_sidebar(self):
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sidebar.set_size_request(228, -1)
        sidebar.set_border_width(12)
        sidebar.get_style_context().add_class("wpe-sidebar")

        lib_title = Gtk.Label(label="BIBLIOTECA", xalign=0)
        lib_title.get_style_context().add_class("wpe-detail-section-title")
        sidebar.pack_start(lib_title, False, False, 2)

        self.tab_buttons = {}
        first = None
        for key in TABS:
            btn, _ = make_nav_radio(first, TAB_ICONS[key], TAB_LABELS[key], show_count=True)
            if first is None:
                first = btn
            btn.set_active(key == self.current_tab)
            btn.connect("toggled", self.on_tab_toggled, key)
            sidebar.pack_start(btn, False, False, 0)
            self.tab_buttons[key] = btn

        sidebar.pack_start(Gtk.Separator(), False, False, 6)
        tools_title = Gtk.Label(label="HERRAMIENTAS", xalign=0)
        tools_title.get_style_context().add_class("wpe-detail-section-title")
        sidebar.pack_start(tools_title, False, False, 2)

        workshop_btn = make_nav_button("network-workgroup-symbolic", "Workshop")
        workshop_btn.connect("clicked", self.on_open_workshop_browser)
        sidebar.pack_start(workshop_btn, False, False, 0)

        random_nav_btn = make_nav_button("media-playlist-shuffle-symbolic", "Sorpréndeme")
        random_nav_btn.set_tooltip_text("Aplica un fondo al azar respetando los filtros actuales")
        random_nav_btn.connect("clicked", self.on_random_clicked)
        sidebar.pack_start(random_nav_btn, False, False, 0)

        rot_nav_btn = make_nav_button("media-playlist-repeat-symbolic", "Rotación")
        rot_nav_btn.connect("clicked", self.on_open_playlist_window)
        sidebar.pack_start(rot_nav_btn, False, False, 0)

        prof_nav_btn = make_nav_button("preferences-desktop-symbolic", "Perfiles")
        prof_nav_btn.connect("clicked", self._open_profiles)
        sidebar.pack_start(prof_nav_btn, False, False, 0)

        sidebar.pack_start(Gtk.Separator(), False, False, 6)
        monitors_title = Gtk.Label(label="MONITORES", xalign=0)
        monitors_title.get_style_context().add_class("wpe-detail-section-title")
        sidebar.pack_start(monitors_title, False, False, 2)

        self.sidebar_monitors_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sidebar.pack_start(self.sidebar_monitors_box, False, False, 0)
        self._fill_sidebar_monitors()

        sidebar.pack_start(Gtk.Box(), True, True, 0)  # empuja "Ahora en pantalla" y "Ajustes" abajo

        sidebar.pack_start(self._build_now_playing_card(), False, False, 4)

        settings_btn = make_nav_button("preferences-system-symbolic", "Ajustes y tema")
        settings_btn.connect("clicked", self.on_open_settings)
        sidebar.pack_start(settings_btn, False, False, 0)

        return sidebar

    def _build_now_playing_card(self):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("wpe-now-playing")

        hdr = Gtk.Label(label="AHORA EN PANTALLA", xalign=0)
        hdr.get_style_context().add_class("wpe-detail-section-title")
        card.pack_start(hdr, False, False, 0)

        self.now_playing_image = RoundedImage(self.placeholder_pixbuf, width=190, height=106, radius=8)
        card.pack_start(self.now_playing_image, False, False, 0)

        self.now_playing_title = Gtk.Label(label="-", xalign=0)
        self.now_playing_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.now_playing_title.set_max_width_chars(22)
        self.now_playing_title.get_style_context().add_class("wpe-now-playing-title")
        card.pack_start(self.now_playing_title, False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        btn_row.set_homogeneous(True)

        self.now_playing_audio_btn = Gtk.Button()
        self.now_playing_audio_btn.set_image(
            Gtk.Image.new_from_icon_name("audio-volume-muted-symbolic", Gtk.IconSize.BUTTON)
        )
        self.now_playing_audio_btn.set_tooltip_text("Silenciar / activar audio del monitor activo")
        self.now_playing_audio_btn.connect("clicked", lambda *_: self.audio_toggle.set_active(not self.audio_toggle.get_active()))
        btn_row.pack_start(self.now_playing_audio_btn, True, True, 0)

        cust_btn = Gtk.Button()
        cust_btn.set_image(Gtk.Image.new_from_icon_name("preferences-desktop-symbolic", Gtk.IconSize.BUTTON))
        cust_btn.set_tooltip_text("Personalizar propiedades del fondo activo")
        cust_btn.connect("clicked", self._on_now_playing_customize)
        btn_row.pack_start(cust_btn, True, True, 0)

        next_rand_btn = Gtk.Button()
        next_rand_btn.set_image(Gtk.Image.new_from_icon_name("media-playlist-shuffle-symbolic", Gtk.IconSize.BUTTON))
        next_rand_btn.set_tooltip_text("Siguiente fondo aleatorio")
        next_rand_btn.connect("clicked", self.on_random_clicked)
        btn_row.pack_start(next_rand_btn, True, True, 0)

        card.pack_start(btn_row, False, False, 0)
        return card

    def _build_selection_bar(self):
        rev = Gtk.Revealer()
        rev.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        rev.set_transition_duration(170)
        rev.set_halign(Gtk.Align.CENTER)
        rev.set_valign(Gtk.Align.END)
        rev.set_reveal_child(False)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.get_style_context().add_class("wpe-selection-bar")

        self.selection_count_label = Gtk.Label(label="0 seleccionados")
        bar.pack_start(self.selection_count_label, False, False, 4)

        rot_btn = icon_button("A rotación", "media-playlist-repeat-symbolic")
        rot_btn.connect("clicked", self._on_bulk_add_rotation)
        bar.pack_start(rot_btn, False, False, 0)

        hide_btn = icon_button("Ocultar", "list-remove-symbolic")
        hide_btn.connect("clicked", self.on_toggle_hidden_clicked)
        bar.pack_start(hide_btn, False, False, 0)

        del_btn = icon_button("Borrar", "user-trash-symbolic")
        del_btn.get_style_context().add_class("wpe-destructive")
        del_btn.connect("clicked", self.on_unsubscribe_clicked)
        bar.pack_start(del_btn, False, False, 0)

        clear_btn = Gtk.Button()
        clear_btn.set_image(Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON))
        clear_btn.set_tooltip_text("Deseleccionar todos")
        clear_btn.connect("clicked", lambda *_: self.flowbox.unselect_all())
        bar.pack_start(clear_btn, False, False, 0)

        rev.add(bar)
        return rev

    def _on_now_playing_customize(self, *_args):
        wid = self.assignments.get(self.target_monitor)
        if not wid:
            self._toast("No hay ningún fondo activo en esta pantalla", "dialog-information-symbolic")
            return
        item = self.items_by_id.get(wid, {})
        dialog = PropertiesDialog(self, wid, item.get("title", wid), on_saved=self._on_properties_saved)
        dialog.run_and_handle()

    def _on_bulk_add_rotation(self, *_args):
        ids = self.get_selected_ids()
        if not ids:
            return
        playlists = load_playlists()
        data = playlists.setdefault(
            self.target_monitor,
            {"enabled": False, "interval_minutes": 30, "items": [], "current_index": 0, "last_switch": 0},
        )
        items = data.setdefault("items", [])
        added = 0
        for wid in ids:
            if wid not in items:
                items.append(wid)
                added += 1
        save_playlists(playlists)
        self._toast(
            f"Añadidos {added} fondo(s) a la rotación de {self.target_monitor}"
            if added else "Los fondos seleccionados ya estaban en la rotación",
            "media-playlist-repeat-symbolic",
        )
        self.flowbox.unselect_all()

    def _update_now_playing_card(self):
        if not hasattr(self, "now_playing_image"):
            return
        wid = self.assignments.get(self.target_monitor)
        item = self.items_by_id.get(wid) if wid else None
        pb = item.get("pixbuf") if item else self.placeholder_pixbuf
        self.now_playing_image.set_from_pixbuf(pb or self.placeholder_pixbuf)
        title = item["title"] if item else (wid or "Sin fondo")
        self.now_playing_title.set_text(title)
        self.now_playing_title.set_tooltip_text(f"{self.target_monitor}: {title}")
        if hasattr(self, "now_playing_audio_btn"):
            muted = self.audio.get(self.target_monitor, {}).get("muted", True)
            icon = "audio-volume-high-symbolic" if not muted else "audio-volume-muted-symbolic"
            self.now_playing_audio_btn.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))

    def _build_monitor_row(self):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_no_show_all(True)
        title = Gtk.Label(label="PANTALLA:", xalign=0)
        title.get_style_context().add_class("wpe-detail-section-title")
        title.show()
        box.pack_start(title, False, False, 0)
        self.chips_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.pack_start(self.chips_box, False, False, 0)
        self._fill_chips()
        box.set_visible(len(self.monitors) > 1)
        return box

    def _build_bottom_bar(self):
        bottom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bottom_box.get_style_context().add_class("wpe-bottom-bar")

        self.status_label = Gtk.Label(label="Cargando...")
        self.status_label.set_halign(Gtk.Align.START)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.get_style_context().add_class("dim-label")
        bottom_box.pack_start(self.status_label, True, True, 0)

        self.show_hidden_check = Gtk.CheckButton(label="Mostrar ocultos")
        self.show_hidden_check.connect("toggled", self.on_show_hidden_toggled)
        bottom_box.pack_start(self.show_hidden_check, False, False, 0)

        self._build_bulk_actions_menu(bottom_box)

        refresh_btn = icon_button("Actualizar", "view-refresh-symbolic")
        refresh_btn.connect("clicked", self.on_refresh_clicked)
        bottom_box.pack_end(refresh_btn, False, False, 0)

        return bottom_box

    def _build_bulk_actions_menu(self, bottom_box):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(8)

        def add_action(label, icon_name, handler):
            btn = icon_button(label, icon_name)
            btn.set_relief(Gtk.ReliefStyle.NONE)

            def _on_click(_btn):
                popover.popdown()
                handler(_btn)

            btn.connect("clicked", _on_click)
            box.pack_start(btn, False, False, 0)

        add_action("Ocultar/Mostrar seleccionados", "list-remove-symbolic", self.on_toggle_hidden_clicked)
        add_action("Desuscribirse (seleccionados)", "user-trash-symbolic", self.on_unsubscribe_clicked)
        box.pack_start(Gtk.Separator(), False, False, 2)
        add_action("Desactivar fondos web", "dialog-password-symbolic", self._disable_web_wallpapers)
        add_action("Comprobar fondos nuevos / biblioteca...", "system-search-symbolic", self._open_health_check)
        add_action("Reparar toda la biblioteca", "applications-utilities-symbolic", self.on_repair_all_clicked)
        add_action("Diagnóstico...", "dialog-information-symbolic", self._open_diagnostics)
        add_action("Perfiles de escritorio...", "preferences-desktop-symbolic", self._open_profiles)
        add_action("Reparaciones (deshacer)...", "edit-undo-symbolic", self._open_repairs)
        add_action("Limpiar espacio...", "edit-clear-all-symbolic", self._open_cleanup)
        box.pack_start(Gtk.Separator(), False, False, 2)
        add_action("Nikke Stage: personajes...", "avatar-default-symbolic", self._open_stage_characters)
        box.show_all()
        popover.add(box)

        menu_btn = Gtk.MenuButton()
        menu_btn.set_image(Gtk.Image.new_from_icon_name("view-more-symbolic", Gtk.IconSize.BUTTON))
        menu_btn.set_tooltip_text("Acciones en lote sobre la seleccion")
        menu_btn.set_popover(popover)
        bottom_box.pack_start(menu_btn, False, False, 0)

    def _build_detail_panel(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_size_request(320, -1)
        outer.get_style_context().add_class("wpe-detail-panel")

        # Barra superior de acento ambiental (tinte del fondo seleccionado)
        self.detail_accent_bar = Gtk.Box()
        self.detail_accent_bar.get_style_context().add_class("wpe-detail-accent-bar")
        self.detail_accent_bar.get_style_context().add_provider(
            self._detail_accent_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER
        )
        outer.pack_start(self.detail_accent_bar, False, False, 0)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        top_row.set_border_width(10)
        top_label = Gtk.Label(label="DETALLE", xalign=0)
        top_label.get_style_context().add_class("wpe-detail-section-title")
        top_row.pack_start(top_label, True, True, 0)

        close_btn = Gtk.Button()
        close_btn.set_relief(Gtk.ReliefStyle.NONE)
        close_btn.set_image(Gtk.Image.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON))
        close_btn.connect("clicked", lambda *_: self.flowbox.unselect_all())
        top_row.pack_end(close_btn, False, False, 0)
        outer.pack_start(top_row, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.get_style_context().add_class("wpe-borderless-scroll")
        outer.pack_start(scroll, True, True, 0)

        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        panel.set_margin_start(14)
        panel.set_margin_end(14)
        panel.set_margin_bottom(14)
        scroll.add(panel)

        # Portada panorámica redondeada + botón flotante de prueba en vivo
        preview_overlay = Gtk.Overlay()
        self.detail_image = RoundedImage(self.placeholder_pixbuf, width=286, height=161, radius=12)
        preview_overlay.add(self.detail_image)

        play_fab = Gtk.Button()
        play_fab.set_relief(Gtk.ReliefStyle.NONE)
        play_fab.get_style_context().add_class("wpe-play-fab")
        play_fab.set_image(Gtk.Image.new_from_icon_name("media-playback-start-symbolic", Gtk.IconSize.BUTTON))
        play_fab.set_tooltip_text(f"Probar en ventana ({PREVIEW_SECONDS} s)")
        play_fab.set_halign(Gtk.Align.END)
        play_fab.set_valign(Gtk.Align.END)
        play_fab.set_margin_end(10)
        play_fab.set_margin_bottom(10)
        play_fab.connect("clicked", self._on_detail_live_preview)
        preview_overlay.add_overlay(play_fab)

        detail_eb = Gtk.EventBox()
        detail_eb.set_visible_window(False)
        detail_eb.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        detail_eb.add(preview_overlay)
        detail_eb.connect("enter-notify-event", lambda *_: (self.detail_image.start_animation(), False)[1])
        detail_eb.connect("leave-notify-event", lambda _w, e: (
            False if e.detail == Gdk.NotifyType.INFERIOR else (self.detail_image.stop_animation(), False)[1]
        ))
        panel.pack_start(detail_eb, False, False, 0)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.detail_title = Gtk.Label(xalign=0)
        self.detail_title.set_line_wrap(True)
        self.detail_title.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        # Sin esto GTK3 pide el ancho del texto en una línea y el panel se sale de la ventana
        self.detail_title.set_max_width_chars(1)
        self.detail_title.get_style_context().add_class("wpe-detail-title")
        title_row.pack_start(self.detail_title, True, True, 0)
        self.detail_heart = Gtk.ToggleButton()
        self.detail_heart.set_relief(Gtk.ReliefStyle.NONE)
        self.detail_heart.get_style_context().add_class("wpe-heart")
        self.detail_heart.connect("toggled", self._on_detail_heart_toggled)
        title_row.pack_start(self.detail_heart, False, False, 0)
        panel.pack_start(title_row, False, False, 0)

        # Acción principal protagonista
        self.detail_assign_btn = icon_button("Asignar", "emblem-ok-symbolic")
        self.detail_assign_btn.get_style_context().add_class("suggested-action")
        self.detail_assign_btn.connect("clicked", self._on_detail_assign_clicked)
        panel.pack_start(self.detail_assign_btn, False, False, 0)

        # Rejilla compacta 2x2 de acciones secundarias
        actions_grid = Gtk.Grid()
        actions_grid.set_row_spacing(6)
        actions_grid.set_column_spacing(6)
        actions_grid.set_column_homogeneous(True)

        preview_btn = icon_button("Vista previa", "view-fullscreen-symbolic")
        preview_btn.connect("clicked", self._on_detail_preview_clicked)
        actions_grid.attach(preview_btn, 0, 0, 1, 1)

        live_btn = icon_button("Probar", "media-playback-start-symbolic")
        live_btn.set_tooltip_text(f"Abre el fondo en una ventana propia durante {PREVIEW_SECONDS} s, sin tocar el escritorio")
        live_btn.connect("clicked", self._on_detail_live_preview)
        actions_grid.attach(live_btn, 1, 0, 1, 1)

        rotation_btn = icon_button("Rotación", "media-playlist-repeat-symbolic")
        rotation_btn.set_tooltip_text("Añadir a la lista de rotación del monitor activo")
        rotation_btn.connect("clicked", self._on_detail_add_rotation)
        actions_grid.attach(rotation_btn, 0, 1, 1, 1)

        customize_btn = icon_button("Personalizar", "preferences-desktop-symbolic")
        customize_btn.connect("clicked", self._on_detail_customize_clicked)
        actions_grid.attach(customize_btn, 1, 1, 1, 1)

        panel.pack_start(actions_grid, False, False, 0)

        self.detail_repair_btn = icon_button("Reparar fallo conocido", "applications-utilities-symbolic")
        self.detail_repair_btn.connect("clicked", self._on_detail_repair_clicked)
        self.detail_repair_btn.show_all()
        self.detail_repair_btn.set_no_show_all(True)
        self.detail_repair_btn.set_visible(False)
        panel.pack_start(self.detail_repair_btn, False, False, 0)

        panel.pack_start(Gtk.Separator(), False, False, 4)

        info_title = Gtk.Label(label="INFORMACION", xalign=0)
        info_title.get_style_context().add_class("wpe-detail-section-title")
        panel.pack_start(info_title, False, False, 0)

        self.detail_info_grid = Gtk.Grid()
        self.detail_info_grid.set_row_spacing(5)
        self.detail_info_grid.set_column_spacing(10)
        panel.pack_start(self.detail_info_grid, False, False, 0)

        tags_title = Gtk.Label(label="ETIQUETAS (clic para filtrar)", xalign=0)
        tags_title.get_style_context().add_class("wpe-detail-section-title")
        panel.pack_start(tags_title, False, False, 4)

        self.detail_tags_box = Gtk.FlowBox()
        self.detail_tags_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.detail_tags_box.set_max_children_per_line(4)
        self.detail_tags_box.set_min_children_per_line(1)
        self.detail_tags_box.set_row_spacing(4)
        self.detail_tags_box.set_column_spacing(4)
        panel.pack_start(self.detail_tags_box, False, False, 0)

        panel.pack_start(Gtk.Separator(), False, False, 4)

        # Acciones discretas al pie
        danger_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        danger_row.set_homogeneous(True)
        self.detail_hide_btn = icon_button("Ocultar", "list-remove-symbolic")
        self.detail_hide_btn.connect("clicked", self._on_detail_hide_clicked)
        danger_row.pack_start(self.detail_hide_btn, True, True, 0)

        unsub_btn = icon_button("Borrar", "user-trash-symbolic")
        unsub_btn.set_tooltip_text("Desuscribirse y borrar localmente")
        unsub_btn.get_style_context().add_class("wpe-destructive")
        unsub_btn.connect("clicked", self._on_detail_unsub_clicked)
        danger_row.pack_start(unsub_btn, True, True, 0)
        panel.pack_start(danger_row, False, False, 0)

        return outer

    # -- Carga y cuadricula ---------------------------------------------------

    def populate(self):
        self.known_bad = load_known_bad()
        self.compat_history = compat.load_history()
        self.all_items = load_wallpapers()
        self.items_by_id = {item["id"]: item for item in self.all_items}

        all_tags = set()
        pending_thumb_ids = []
        for item in self.all_items:
            all_tags.update(item["tags"])
            if item["thumb"] and os.path.isfile(item["thumb"]):
                try:
                    item["pixbuf"] = GdkPixbuf.Pixbuf.new_from_file(item["thumb"])
                except Exception:
                    item["pixbuf"] = self.placeholder_pixbuf
            else:
                item["pixbuf"] = self.placeholder_pixbuf
                if item.get("preview_path"):
                    pending_thumb_ids.append(item["id"])

        self.filters_btn.set_tag_options(sorted(all_tags, key=str.lower))

        for mon in self.monitors:
            self.update_monitor_label(mon)

        self.rebuild_cards()
        self._sync_speed_combo()
        self._update_sidebar_counts()
        self._refresh_filter_state()
        if self.accent_mode == "auto":
            self._apply_current_theme()

        threading.Thread(target=self._compute_colors_thread, args=(list(self.all_items),), daemon=True).start()

        if pending_thumb_ids:
            threading.Thread(target=self._generate_thumbs_thread, args=(pending_thumb_ids,), daemon=True).start()

        return False

    def _compute_colors_thread(self, items):
        computed = {}
        for item in items:
            wid = item["id"]
            if wid in self.color_buckets:
                continue
            src = item.get("pixbuf")
            if src is None or src is self.placeholder_pixbuf:
                src = item.get("thumb") or item.get("preview_path")
            bucket = classify_dominant_color(src)
            if bucket:
                computed[wid] = bucket
        if computed:
            GLib.idle_add(self._merge_color_buckets, computed)

    def _merge_color_buckets(self, computed):
        self.color_buckets.update(computed)
        if self.selected_color:
            self.flowbox.invalidate_filter()
            self._refresh_filter_state()
        return False

    def _color_for(self, wid):
        bucket = self.color_buckets.get(wid)
        if bucket is not None:
            return bucket
        item = self.items_by_id.get(wid)
        if not item:
            return None
        src = item.get("pixbuf")
        if src is None or src is self.placeholder_pixbuf:
            src = item.get("thumb") or item.get("preview_path")
        bucket = classify_dominant_color(src)
        if bucket:
            self.color_buckets[wid] = bucket
        return bucket

    def _generate_thumbs_thread(self, ids):
        for wid in ids:
            item = self.items_by_id.get(wid)
            if not item or not item.get("preview_path"):
                continue
            thumb_path = os.path.join(CACHE_DIR, f"{wid}.png")
            if build_thumb(item["preview_path"], thumb_path):
                GLib.idle_add(self._apply_generated_thumb, wid, thumb_path)

    def _apply_generated_thumb(self, wid, thumb_path):
        item = self.items_by_id.get(wid)
        if not item:
            return False
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(thumb_path)
        except Exception:
            return False
        item["thumb"] = thumb_path
        item["pixbuf"] = pixbuf
        bucket = classify_dominant_color(pixbuf)
        if bucket:
            self.color_buckets[wid] = bucket
        card = self.cards.get(wid)
        if card:
            card.set_pixbuf(pixbuf)
        for mon, assigned_wid in self.assignments.items():
            if assigned_wid == wid:
                self.update_monitor_label(mon)
        return False

    def rebuild_cards(self):
        for child in list(self.flowbox.get_children()):
            self.flowbox.remove(child)
        self.cards = {}

        for item in self.all_items:
            card = self._build_card(item)
            self.flowbox.add(card)
            self.cards[item["id"]] = card

        self.flowbox.show_all()
        self.flowbox.invalidate_filter()
        self.flowbox.invalidate_sort()

    def _compat_for(self, wid):
        item = self.items_by_id.get(wid)
        if not item:
            return compat.UNTESTED, "", ""
        return compat.status(item, self.known_bad, self.compat_history, web_wallpapers_allowed())

    def _badge_for(self, wid):
        state, label, _ = self._compat_for(wid)
        if state in (compat.FAILED, compat.BLOCKED):
            return label
        if wid in self.hidden_ids:
            return "Oculto"
        if state == compat.OK:
            return "✓"
        return None

    def _update_card_badge(self, wid):
        card = self.cards.get(wid)
        if card:
            card.set_badge(self._badge_for(wid))
            card.set_tooltip_text(self._compat_for(wid)[2] or None)

    def _build_card(self, item):
        wid = item["id"]
        subtitle_parts = []
        if item.get("preset"):
            subtitle_parts.append("Preset")
        if item.get("tags"):
            subtitle_parts.append(item["tags"][0])
        if item.get("rating") and item["rating"] not in ("Everyone", "Desconocido"):
            subtitle_parts.append(item["rating"])
        subtitle = " · ".join(subtitle_parts)

        card = WallpaperCard(
            wid, item["title"], subtitle, item["pixbuf"],
            favorite=wid in self.favorite_ids, badge=self._badge_for(wid),
            assigned=(self.assignments.get(self.target_monitor) == wid),
            kind=item.get("type"),
            preview_path=item.get("preview_path"),
            card_size=CARD_SIZES.get(self.card_size_key, CARD_SIZE),
            assigned_label=f"En {self.target_monitor}",
            showcase=self.showcase_mode,
        )
        if wid == self._applying_by_monitor.get(self.target_monitor):
            card.set_applying(True)
        card.on_assign = self.assign_and_apply
        card.on_preview = self.show_preview
        card.on_live_preview = self.start_live_preview
        card.on_toggle_favorite = self.on_card_favorite_toggled
        card.on_context_menu = self.show_context_menu
        return card

    def _refresh_assigned_badges(self):
        current = self.assignments.get(self.target_monitor)
        applying = self._applying_by_monitor.get(self.target_monitor)
        label = f"En {self.target_monitor}"
        for wid, card in self.cards.items():
            card.set_assigned(wid == current, label=label)
            card.set_applying(wid == applying)

    def _set_applying(self, monitor, wid):
        prev_wid = self._applying_by_monitor.pop(monitor, None)
        if prev_wid and prev_wid in self.cards:
            self.cards[prev_wid].set_applying(False)
        old_timer = self._applying_timeouts.pop(monitor, None)
        if old_timer is not None:
            try:
                GLib.source_remove(old_timer)
            except Exception:
                pass
        if wid:
            self._applying_by_monitor[monitor] = wid
            if monitor == self.target_monitor and wid in self.cards:
                self.cards[wid].set_applying(True)
            self._applying_timeouts[monitor] = GLib.timeout_add_seconds(
                12, lambda m=monitor, w=wid: (
                    self._set_applying(m, None) if self._applying_by_monitor.get(m) == w else None, False
                )[1]
            )

    # -- Tema, toasts, contadores y filtros activos ---------------------------

    def _toast(self, message, icon_name="emblem-ok-symbolic", duration_ms=2600):
        if hasattr(self, "toast_overlay") and self.toast_overlay is not None:
            self.toast_overlay.show_toast(message, icon_name=icon_name, duration_ms=duration_ms)

    def _apply_current_theme(self):
        accent_hex = None
        if self.accent_mode == "custom" and isinstance(self.custom_accent, str):
            accent_hex = self.custom_accent
        elif self.accent_mode == "auto":
            active_wid = self.assignments.get(self.target_monitor)
            item = self.items_by_id.get(active_wid) if active_wid else None
            is_light = THEME_PRESETS.get(self.theme_name, THEME_PRESETS[DEFAULT_THEME])["light"]
            if item:
                src = item.get("pixbuf") or item.get("thumb") or item.get("preview_path")
                if src is not None and src is not self.placeholder_pixbuf:
                    accent_hex = extract_dominant_color(src, is_light_theme=is_light)
        apply_css(self.theme_name, accent_hex=accent_hex, style_density=self.style_density)

    def _set_theme(self, theme_name, accent_mode=None, custom_accent=None, style_density=None, notify=True):
        if theme_name in THEME_PRESETS:
            self.theme_name = theme_name
        if accent_mode in ("preset", "auto", "custom"):
            self.accent_mode = accent_mode
        if isinstance(custom_accent, str) and custom_accent.startswith("#") and len(custom_accent) == 7:
            self.custom_accent = custom_accent
        if style_density in ("rounded", "compact"):
            self.style_density = style_density
        self._apply_current_theme()
        self.save_current_ui_state()
        if notify:
            label = THEME_PRESETS[self.theme_name]["label"]
            extra = (
                " + acento automático" if self.accent_mode == "auto"
                else (f" + acento {self.custom_accent}" if self.accent_mode == "custom" else "")
            )
            self._toast(f"Tema: {label}{extra}", "applications-graphics-symbolic")

    def on_card_size_toggled(self, btn, key):
        if not btn.get_active() or key not in CARD_SIZES:
            return
        self.card_size_key = key
        w, h = CARD_SIZES[key]
        for card in self.cards.values():
            card.set_card_size(w, h)
        self.save_current_ui_state()

    def on_showcase_toggled(self, btn):
        self.showcase_mode = bool(btn.get_active())
        spacing = 8 if self.showcase_mode else 12
        self.flowbox.set_row_spacing(spacing)
        self.flowbox.set_column_spacing(spacing)
        for card in self.cards.values():
            card.set_showcase_mode(self.showcase_mode)
        self.save_current_ui_state()
        self._toast(
            "Modo escaparate activado (solo portadas)" if self.showcase_mode else "Vista clásica con títulos",
            "view-grid-symbolic",
            duration_ms=1800,
        )

    def on_color_filter_toggled(self, btn, color_key):
        if self._suppress_color_toggle:
            return
        self._suppress_color_toggle = True
        try:
            if btn.get_active():
                self.selected_color = color_key
                for k, other in self.color_buttons.items():
                    if k != color_key and other.get_active():
                        other.set_active(False)
            elif self.selected_color == color_key:
                self.selected_color = None
        finally:
            self._suppress_color_toggle = False
        self.flowbox.invalidate_filter()
        self._refresh_filter_state()

    def _clear_color_filter(self):
        if self.selected_color is None:
            return
        self._suppress_color_toggle = True
        try:
            for btn in self.color_buttons.values():
                if btn.get_active():
                    btn.set_active(False)
            self.selected_color = None
        finally:
            self._suppress_color_toggle = False
        self.flowbox.invalidate_filter()
        self._refresh_filter_state()

    def on_random_clicked(self, *_args):
        candidates = [
            it for it in self.all_items
            if self._item_matches_current_filters(it) and it["id"] not in self.known_bad
        ]
        if not candidates:
            self._toast("No hay fondos disponibles en la vista actual", "dialog-warning-symbolic")
            return
        current = self.assignments.get(self.target_monitor)
        pool = [it for it in candidates if it["id"] != current] if len(candidates) > 1 else candidates
        chosen = random.choice(pool)
        self.assign_and_apply(chosen["id"])
        self._toast(f"Sorpréndeme ({self.target_monitor}): {chosen['title']}", "media-playlist-shuffle-symbolic")

    def _update_sidebar_counts(self):
        total_visible = sum(1 for it in self.all_items if it["id"] not in self.hidden_ids)
        favs = sum(1 for it in self.all_items if it["id"] in self.favorite_ids and it["id"] not in self.hidden_ids)
        recents = sum(1 for it in self.all_items if it["id"] in self.recent_ids and it["id"] not in self.hidden_ids)
        animated = sum(
            1 for it in self.all_items
            if it.get("type") in ("Video", "Web") and it["id"] not in self.hidden_ids
        )
        hidden = sum(1 for it in self.all_items if it["id"] in self.hidden_ids)
        counts = {
            "Todos": total_visible,
            "Favoritos": favs,
            "Recientes": recents,
            "Animados": animated,
            "Ocultos": hidden,
        }
        for key, btn in self.tab_buttons.items():
            lbl = getattr(btn, "count_label", None)
            if lbl is not None:
                val = counts.get(key, 0)
                lbl.set_text(str(val))
                lbl.set_visible(val > 0 or key == "Todos")

    def _has_active_filters(self):
        if self.search_entry.get_text().strip() or self.selected_color:
            return True
        if self.filters_btn.get_selected_tags() or self.filters_btn.get_selected_types():
            return True
        ratings = self.filters_btn.get_selected_ratings()
        if ratings and ratings != ["Everyone"]:
            return True
        return False

    def _update_active_filter_chips(self):
        for child in list(self.active_filters_box.get_children()):
            self.active_filters_box.remove(child)

        chips = []
        query = self.search_entry.get_text().strip()
        if query:
            chips.append((f'«{query}» ×', lambda *_: self.search_entry.set_text("")))
        if self.selected_color:
            cname = COLOR_BUCKET_LABELS.get(self.selected_color, self.selected_color)
            chips.append((f"● {cname} ×", lambda *_: self._clear_color_filter()))
        for tag in self.filters_btn.get_selected_tags():
            chips.append((f"#{tag} ×", lambda _b, t=tag: self.filters_btn.set_tag_active(t, False)))
        for kind in self.filters_btn.get_selected_types():
            chips.append((f"{kind} ×", lambda _b, k=kind: self.filters_btn.set_type_active(k, False)))
        ratings = self.filters_btn.get_selected_ratings()
        if ratings and ratings != ["Everyone"]:
            for r in ratings:
                chips.append((f"{r} ×", lambda _b, rt=r: self.filters_btn.set_rating_active(rt, False)))

        if not chips:
            self.active_filters_box.hide()
            return

        for text, cb in chips:
            btn = Gtk.Button(label=text)
            btn.get_style_context().add_class("wpe-filter-chip")
            btn.connect("clicked", cb)
            btn.show_all()
            self.active_filters_box.pack_start(btn, False, False, 0)

        clear_btn = Gtk.Button(label="Limpiar filtros")
        clear_btn.get_style_context().add_class("wpe-clear-filters")
        clear_btn.connect("clicked", lambda *_: self._clear_all_filters())
        clear_btn.show_all()
        self.active_filters_box.pack_start(clear_btn, False, False, 4)

        self.active_filters_box.show()

    def _clear_all_filters(self):
        self.search_entry.set_text("")
        self._clear_color_filter()
        self.filters_btn.clear_all(default_ratings=("Everyone",))
        self._refresh_filter_state()

    def _item_matches_current_filters(self, item):
        wid = item["id"]
        if not self._passes_tab_filter(wid):
            return False
        if self.selected_color and self._color_for(wid) != self.selected_color:
            return False
        query = self.search_entry.get_text().strip().lower()
        if query and query not in item["title"].lower():
            return False
        selected_tags = self.filters_btn.get_selected_tags()
        if selected_tags and not all(t in item["tags"] for t in selected_tags):
            return False
        selected_ratings = self.filters_btn.get_selected_ratings()
        if selected_ratings and item["rating"] not in selected_ratings:
            return False
        selected_types = self.filters_btn.get_selected_types()
        if selected_types and item["type"] not in selected_types:
            return False
        return True

    def _refresh_filter_state(self):
        self._update_active_filter_chips()
        visible = sum(1 for item in self.all_items if self._item_matches_current_filters(item))
        total = len(self.all_items)
        tab_name = TAB_LABELS.get(self.current_tab, self.current_tab)
        if hasattr(self, "header_subtitle"):
            self.header_subtitle.set_text(
                f"{tab_name} · {visible} de {total} · {self.target_monitor}"
                if visible != total else f"{tab_name} · {total} fondos · {self.target_monitor}"
            )
        if hasattr(self, "status_label") and total:
            self.status_label.set_text(
                f"Mostrando {visible} de {total} wallpapers" if visible != total else f"{total} wallpapers"
            )

        if visible == 0 and total > 0:
            if self._has_active_filters():
                self.empty_icon.set_from_icon_name("system-search-symbolic", Gtk.IconSize.DIALOG)
                self.empty_title.set_text("Ningún fondo coincide con los filtros")
                self.empty_subtitle.set_text("Prueba con otra búsqueda o quita algún filtro activo.")
                self.empty_clear_btn.set_visible(True)
            elif self.current_tab == "Favoritos":
                self.empty_icon.set_from_icon_name("starred-symbolic", Gtk.IconSize.DIALOG)
                self.empty_title.set_text("Todavía no tienes favoritos")
                self.empty_subtitle.set_text("Pulsa la estrella en cualquier fondo para guardarlo aquí.")
                self.empty_clear_btn.set_visible(False)
            elif self.current_tab == "Recientes":
                self.empty_icon.set_from_icon_name("document-open-recent-symbolic", Gtk.IconSize.DIALOG)
                self.empty_title.set_text("Sin historial reciente")
                self.empty_subtitle.set_text("Los fondos que apliques aparecerán ordenados aquí.")
                self.empty_clear_btn.set_visible(False)
            elif self.current_tab == "Ocultos":
                self.empty_icon.set_from_icon_name("view-conceal-symbolic", Gtk.IconSize.DIALOG)
                self.empty_title.set_text("No hay fondos ocultos")
                self.empty_subtitle.set_text("Puedes ocultar fondos desde el menú contextual o con la tecla Supr.")
                self.empty_clear_btn.set_visible(False)
            else:
                self.empty_icon.set_from_icon_name("image-x-generic-symbolic", Gtk.IconSize.DIALOG)
                self.empty_title.set_text("No hay fondos en esta vista")
                self.empty_subtitle.set_text("Comprueba los filtros o actualiza la biblioteca.")
                self.empty_clear_btn.set_visible(True)
            self.grid_stack.set_visible_child_name("empty")
        else:
            self.grid_stack.set_visible_child_name("grid")

    # -- Filtro y orden del FlowBox ------------------------------------------

    def _passes_tab_filter(self, wid):
        item = self.items_by_id.get(wid, {})
        if self.current_tab == "Ocultos":
            return wid in self.hidden_ids
        if self.current_tab == "Favoritos":
            return wid in self.favorite_ids and wid not in self.hidden_ids
        if self.current_tab == "Recientes":
            return wid in self.recent_ids and wid not in self.hidden_ids
        if self.current_tab == "Animados":
            # "Scene" puede o no tener movimiento (Wallpaper Engine no expone un
            # flag fiable de estatico/animado); "Video" y "Web" si son siempre
            # dinamicos, asi que la pestana se limita a esos dos tipos.
            return item.get("type") in ("Video", "Web") and wid not in self.hidden_ids
        if self.show_hidden_check.get_active():
            return True
        return wid not in self.hidden_ids  # "Todos"

    def _filter_func(self, flowboxchild):
        card = flowboxchild.get_child()
        item = self.items_by_id.get(card.wid)
        if not item:
            return False
        return self._item_matches_current_filters(item)

    def _sort_func(self, child_a, child_b):
        wid_a, wid_b = child_a.get_child().wid, child_b.get_child().wid

        if self.current_tab == "Recientes":
            order = {wid: i for i, wid in enumerate(self.recent_ids)}
            ia, ib = order.get(wid_a, 10**9), order.get(wid_b, 10**9)
            return -1 if ia < ib else (1 if ia > ib else 0)

        item_a, item_b = self.items_by_id.get(wid_a), self.items_by_id.get(wid_b)
        if not item_a or not item_b:
            return 0
        sort_choice = self.sort_combo.get_active_text() or "Mas reciente primero"
        key_func = SORT_OPTIONS.get(sort_choice, SORT_OPTIONS["Mas reciente primero"])
        reverse = SORT_REVERSE.get(sort_choice, False)
        ka, kb = key_func(item_a), key_func(item_b)
        cmp = -1 if ka < kb else (1 if ka > kb else 0)
        return -cmp if reverse else cmp

    def on_filters_changed(self, *args):
        self.flowbox.invalidate_filter()
        self._refresh_filter_state()

    def on_sort_changed(self, combo):
        self.flowbox.invalidate_sort()
        self.save_current_ui_state()

    def on_tab_toggled(self, btn, label):
        if not btn.get_active():
            return
        if label == "Ocultos" and has_hidden_password() and not self._prompt_hidden_password():
            previous = self.current_tab
            prev_btn = self.tab_buttons.get(previous)
            if prev_btn:
                prev_btn.set_active(True)
            return
        self.current_tab = label
        self.flowbox.invalidate_filter()
        self.flowbox.invalidate_sort()
        self._refresh_filter_state()
        self.save_current_ui_state()

    def on_show_hidden_toggled(self, check):
        if check.get_active() and has_hidden_password() and not self._prompt_hidden_password():
            check.handler_block_by_func(self.on_show_hidden_toggled)
            check.set_active(False)
            check.handler_unblock_by_func(self.on_show_hidden_toggled)
            return
        self.on_filters_changed()

    def _make_pin_entry(self):
        return dialogs.make_pin_entry(self)

    def _prompt_hidden_password(self):
        return dialogs.prompt_pin(self)

    def _monitor_subtitle(self, mon):
        wid = self.assignments.get(mon)
        item = self.items_by_id.get(wid) if wid else None
        return item["title"] if item else (wid or "?")

    def _monitor_pixbuf(self, mon):
        wid = self.assignments.get(mon)
        item = self.items_by_id.get(wid) if wid else None
        return item.get("pixbuf") if item else self.placeholder_pixbuf

    def update_monitor_label(self, mon):
        text = self._monitor_subtitle(mon)
        for labels in (getattr(self, "monitor_chip_subtitles", {}), getattr(self, "sidebar_monitor_subtitles", {})):
            label_widget = labels.get(mon)
            if label_widget:
                label_widget.set_text(text)
        radio = getattr(self, "sidebar_monitor_radios", {}).get(mon)
        if radio is not None and getattr(radio, "thumb_image", None) is not None:
            radio.thumb_image.set_from_pixbuf(self._monitor_pixbuf(mon))
        if mon == self.target_monitor:
            self._update_now_playing_card()

    def _fill_sidebar_monitors(self):
        for child in self.sidebar_monitors_box.get_children():
            child.destroy()
        self.sidebar_monitor_radios = {}
        self.sidebar_monitor_subtitles = {}
        first_mon = None
        for mon in self.monitors:
            btn, subtitle_label = make_nav_radio(
                first_mon, "video-display-symbolic", mon, subtitle=self._monitor_subtitle(mon),
                thumb_pixbuf=self._monitor_pixbuf(mon), use_thumb=True,
            )
            if first_mon is None:
                first_mon = btn
            btn.set_active(mon == self.target_monitor)
            btn.connect("toggled", self.on_monitor_nav_toggled, mon)
            self.sidebar_monitors_box.pack_start(btn, False, False, 0)
            self.sidebar_monitor_radios[mon] = btn
            self.sidebar_monitor_subtitles[mon] = subtitle_label
        self.sidebar_monitors_box.show_all()

    def _fill_chips(self):
        for child in self.chips_box.get_children():
            child.destroy()
        self.monitor_chips = {}
        self.monitor_chip_subtitles = {}
        first = None
        for mon in self.monitors:
            chip, subtitle_label = make_nav_radio(
                first, "video-display-symbolic", mon, subtitle=self._monitor_subtitle(mon)
            )
            if first is None:
                first = chip
            chip.get_style_context().add_class("wpe-chip")
            chip.set_active(mon == self.target_monitor)
            chip.connect("toggled", self.on_monitor_chip_toggled, mon)
            self.chips_box.pack_start(chip, False, False, 0)
            self.monitor_chips[mon] = chip
            self.monitor_chip_subtitles[mon] = subtitle_label
        self.chips_box.show_all()

    def _poll_monitors(self):
        """Detecta pantallas que se conectan o desconectan sin reiniciar la app."""
        found = detect_monitors()
        added, removed = monitor_changes(self.monitors, found)
        if found and (added or removed):
            self._on_monitors_changed(found, added, removed)
        return True

    def _on_monitors_changed(self, found, added, removed):
        self.monitors = found
        if self.target_monitor not in found:
            self.target_monitor = found[0]
        self.assignments = load_current_assignments(found)
        for mon in added:
            self._apply_seen[mon] = load_json(os.path.join(CONF_DIR, f"status_{mon}.json"), {}).get("token")
        self._fill_sidebar_monitors()
        self._fill_chips()
        if hasattr(self, "monitor_strip"):
            self.monitor_strip.set_visible(len(self.monitors) > 1)
        self._set_target_monitor(self.target_monitor)
        notes = []
        if added:
            notes.append("conectada " + ", ".join(added))
        if removed:
            notes.append("desconectada " + ", ".join(removed))
        # Una pantalla recien conectada recupera el fondo que tenia asignado.
        restored = []
        for mon in added:
            wid = load_json(CURRENT_FILE, {}).get(mon)
            if wid and wid != DEFAULT_ID and wid in self.items_by_id:
                subprocess.Popen([APPLY_SCRIPT, f"{mon}={wid}"], stdin=subprocess.DEVNULL)
                restored.append(f"{mon} → {self.items_by_id[wid]['title']}")
        text = "Pantalla " + "; ".join(notes)
        if restored:
            text += ". Restaurando: " + ", ".join(restored)
        self.status_label.set_text(text)

    def on_monitor_chip_toggled(self, chip, mon):
        if chip.get_active():
            self._set_target_monitor(mon)
            radio = self.sidebar_monitor_radios.get(mon)
            if radio and not radio.get_active():
                radio.set_active(True)

    def on_monitor_nav_toggled(self, radio, mon):
        if radio.get_active():
            self._set_target_monitor(mon)
            chip = self.monitor_chips.get(mon)
            if chip and not chip.get_active():
                chip.set_active(True)

    def _set_target_monitor(self, mon):
        self.target_monitor = mon
        self._refresh_assigned_badges()
        if self._detail_wid:
            self._update_detail_panel(self._detail_wid)
        self._sync_scaling_combo()
        self._sync_audio_widgets()
        self._sync_speed_combo()
        self._update_now_playing_card()
        self._refresh_filter_state()
        if self.accent_mode == "auto":
            self._apply_current_theme()
        self.save_current_ui_state()

    def _sync_scaling_combo(self):
        mode = self.scaling.get(self.target_monitor, DEFAULT_SCALING)
        idx = SCALING_MODES.index(mode) if mode in SCALING_MODES else 0
        self.scaling_combo.handler_block_by_func(self.on_scaling_changed)
        self.scaling_combo.set_active(idx)
        self.scaling_combo.handler_unblock_by_func(self.on_scaling_changed)

    def on_scaling_changed(self, combo):
        idx = combo.get_active()
        if idx < 0:
            return
        mode = SCALING_MODES[idx]
        self.scaling[self.target_monitor] = mode
        save_scaling(self.scaling)
        self._reapply_current(self.target_monitor)
        self.status_label.set_text(f"Escalado de {self.target_monitor}: {SCALING_LABELS.get(mode, mode)}")

    def _sync_speed_combo(self):
        speed = self.speed.get(self.target_monitor, DEFAULT_SPEED)
        idx = SPEED_OPTIONS.index(speed) if speed in SPEED_OPTIONS else 0
        self.speed_combo.handler_block_by_func(self.on_speed_changed)
        self.speed_combo.set_active(idx)
        self.speed_combo.handler_unblock_by_func(self.on_speed_changed)
        wid = self.assignments.get(self.target_monitor)
        kind = self.items_by_id.get(wid, {}).get("type")
        supported = engine_supports_speed() and kind in ("Scene", "Video")
        self.speed_combo.set_sensitive(supported)
        self.speed_combo.set_tooltip_text(
            "Velocidad de reproducción de escenas y vídeos" if supported else
            "La velocidad requiere un fondo de escena/vídeo y un motor con --speed")

    def on_speed_changed(self, combo):
        idx = combo.get_active()
        if idx < 0:
            return
        speed = SPEED_OPTIONS[idx]
        self.speed[self.target_monitor] = speed
        save_speed(self.speed)
        self._reapply_current(self.target_monitor)
        self.status_label.set_text(f"Velocidad de {self.target_monitor}: {speed:g}x")

    def _sync_audio_widgets(self):
        conf = self.audio.get(self.target_monitor, {})
        muted = conf.get("muted", True)
        volume = conf.get("volume", DEFAULT_VOLUME)

        self.audio_toggle.handler_block_by_func(self.on_audio_toggled)
        self.audio_toggle.set_active(not muted)
        self.audio_toggle.handler_unblock_by_func(self.on_audio_toggled)

        self.volume_scale.handler_block_by_func(self.on_volume_changed)
        self.volume_scale.set_value(volume)
        self.volume_scale.handler_unblock_by_func(self.on_volume_changed)

        self.volume_scale.set_sensitive(not muted)
        icon = "audio-volume-high-symbolic" if not muted else "audio-volume-muted-symbolic"
        self.audio_toggle.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
        self.audio_toggle.set_tooltip_text(
            f"Audio activado ({self.target_monitor})" if not muted else f"Audio silenciado ({self.target_monitor})"
        )
        if hasattr(self, "now_playing_audio_btn"):
            self.now_playing_audio_btn.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))

    def _save_audio_for_target(self, muted, volume):
        self.audio[self.target_monitor] = {"muted": muted, "volume": volume}
        save_audio(self.audio)
        self._reapply_current(self.target_monitor)

    def on_audio_toggled(self, toggle):
        muted = not toggle.get_active()
        volume = int(self.volume_scale.get_value())
        self._save_audio_for_target(muted, volume)
        self.volume_scale.set_sensitive(not muted)
        icon = "audio-volume-high-symbolic" if not muted else "audio-volume-muted-symbolic"
        self.audio_toggle.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
        if hasattr(self, "now_playing_audio_btn"):
            self.now_playing_audio_btn.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
        self.status_label.set_text(
            f"Audio {'activado' if not muted else 'silenciado'} en {self.target_monitor}"
        )

    def on_volume_changed(self, scale):
        # Solo actualiza el valor en memoria mientras se arrastra; guardar a disco
        # y relanzar el motor se hace al soltar (on_volume_release), para no
        # reiniciar linux-wallpaperengine en cada tick del deslizador.
        if not self.audio_toggle.get_active():
            return
        conf = self.audio.setdefault(self.target_monitor, {"muted": False})
        conf["volume"] = int(scale.get_value())

    def on_volume_release(self, scale, event):
        if self.audio_toggle.get_active():
            self._save_audio_for_target(False, int(scale.get_value()))
        return False

    def _reapply_current(self, monitor):
        wid = self.assignments.get(monitor)
        if wid and self._allow_web_for(wid):
            subprocess.Popen([APPLY_SCRIPT, f"{monitor}={wid}"])

    def _ask_web_permission(self):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
            text="¿Permitir wallpapers web?",
        )
        dialog.format_secondary_text(
            "Los fondos web ejecutan HTML y JavaScript de terceros. "
            "El aislamiento del motor puede ser limitado y no está verificado en esta instalación. "
            "Permítelos solo si confías en su contenido. "
            "Puedes volver a desactivarlos desde el menú de acciones."
        )
        dialog.add_buttons("Cancelar", Gtk.ResponseType.CANCEL,
                           "Permitir wallpapers web", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        accepted = dialog.run() == Gtk.ResponseType.OK
        dialog.destroy()
        return accepted

    def _allow_web_for(self, wid):
        from .apply import project_type
        if project_type(wid) != "web" or web_wallpapers_allowed():
            return True
        if not self._ask_web_permission():
            self.status_label.set_text("Aplicación de fondo web cancelada.")
            return False
        set_web_wallpapers_allowed(True)
        return True

    def _disable_web_wallpapers(self, *_args):
        set_web_wallpapers_allowed(False)
        self.status_label.set_text("Fondos web desactivados para nuevas aplicaciones.")

    def assign_and_apply(self, wid, monitor=None):
        if not self._allow_web_for(wid):
            return
        monitor = monitor or self.target_monitor
        # Una asignacion manual desactiva cualquier rotacion activa en esa pantalla,
        # para que el demonio de rotacion no la sobrescriba mas tarde.
        playlists = load_playlists()
        if playlists.get(monitor, {}).get("enabled"):
            playlists[monitor]["enabled"] = False
            save_playlists(playlists)

        self._set_applying(monitor, wid)
        subprocess.Popen([APPLY_SCRIPT, f"{monitor}={wid}"])
        title = self.items_by_id.get(wid, {}).get("title", wid)
        self.status_label.set_text(f"Aplicando en {monitor}: {title}")
        self._toast(f"Aplicando en {monitor}: {title}", "emblem-ok-symbolic")

    def _refresh_compat(self):
        """Recarga el historial de compatibilidad (lo escribe el vigilante 15 s despues de aplicar) y
        actualiza solo las tarjetas cuyo estado cambio."""
        history = compat.load_history()
        known_bad = load_known_bad()
        changed = {w for w in set(history) | set(self.compat_history) if history.get(w) != self.compat_history.get(w)}
        changed |= {w for w in set(known_bad) | set(self.known_bad) if (w in known_bad) != (w in self.known_bad)}
        self.compat_history, self.known_bad = history, known_bad
        for wid in changed:
            self._update_card_badge(wid)
        if self._detail_wid in changed:
            self._update_detail_panel(self._detail_wid)

    def _poll_apply_status(self):
        self._compat_tick = getattr(self, "_compat_tick", 0) + 1
        if self._compat_tick % 5 == 0:
            self._refresh_compat()
        for monitor in self.monitors:
            state = load_json(os.path.join(CONF_DIR, f"status_{monitor}.json"), {})
            token = state.get("token")
            if not token or token == self._apply_seen.get(monitor):
                continue
            self._apply_seen[monitor] = token
            wid = state.get("id")
            self._set_applying(monitor, None)
            self.assignments = load_current_assignments(self.monitors)
            self.update_monitor_label(monitor)
            self._refresh_assigned_badges()
            self.known_bad = load_known_bad()
            self.compat_history = compat.load_history()
            for card_wid, card in self.cards.items():
                self._update_card_badge(card_wid)
            self._sync_speed_combo()
            if state.get("state") == "rolled_back":
                failed_title = self.items_by_id.get(state.get("failed_id"), {}).get("title", state.get("failed_id"))
                good_title = self.items_by_id.get(wid, {}).get("title", wid)
                self.status_label.set_text(
                    f"{failed_title} falló en {monitor}; se restauró {good_title}. Motivo: {state.get('detail', '')[:200]}")
                dialogs.show_rollback(self, monitor, failed_title, good_title, state.get("detail", ""))
            elif state.get("state") in ("failed", "blocked"):
                title = self.items_by_id.get(wid, {}).get("title", wid)
                self.status_label.set_text(f"No se pudo reproducir {title} en {monitor}: {state.get('detail', '')[:300]}")
            elif state.get("state") == "running":
                self.recent_ids = record_recent(wid)
                title = self.items_by_id.get(wid, {}).get("title", wid)
                self.status_label.set_text(f"Fondo iniciado en {monitor}: {title}")
                self._update_sidebar_counts()
                self.flowbox.invalidate_filter()
                self.flowbox.invalidate_sort()
                self._refresh_filter_state()
                if self.accent_mode == "auto" and monitor == self.target_monitor:
                    self._apply_current_theme()
        return True

    def get_selected_ids(self):
        return [child.get_child().wid for child in self.flowbox.get_selected_children()]

    # -- Favoritos, ocultos, desuscribir --------------------------------------

    def on_card_favorite_toggled(self, wid, is_favorite):
        if is_favorite:
            self.favorite_ids.add(wid)
        else:
            self.favorite_ids.discard(wid)
        save_favorite_ids(self.favorite_ids)
        self._update_sidebar_counts()
        if self.current_tab == "Favoritos":
            self.flowbox.invalidate_filter()
            self._refresh_filter_state()
        title = self.items_by_id.get(wid, {}).get("title", wid)
        self._toast(
            f"Añadido a favoritos: {title}" if is_favorite else f"Quitado de favoritos: {title}",
            "starred-symbolic" if is_favorite else "non-starred-symbolic",
            duration_ms=1900,
        )
        if wid == self._detail_wid:
            self.detail_heart.handler_block_by_func(self._on_detail_heart_toggled)
            self.detail_heart.set_active(is_favorite)
            self.detail_heart.handler_unblock_by_func(self._on_detail_heart_toggled)
            self._update_detail_heart_icon()

    def on_toggle_hidden_clicked(self, button):
        ids = self.get_selected_ids()
        if not ids:
            self.status_label.set_text("Selecciona uno o mas wallpapers primero")
            return
        currently_hidden = sum(1 for wid in ids if wid in self.hidden_ids)
        make_hidden = currently_hidden < len(ids)
        for wid in ids:
            self._set_hidden(wid, make_hidden)
        save_hidden_ids(self.hidden_ids)
        self._update_sidebar_counts()
        self.flowbox.invalidate_filter()
        self._refresh_filter_state()
        action = "Ocultado(s)" if make_hidden else "Mostrado(s) de nuevo"
        self.status_label.set_text(f"{action}: {len(ids)} wallpaper(s)")
        self._toast(f"{action}: {len(ids)} fondo(s)", "view-conceal-symbolic" if make_hidden else "view-reveal-symbolic")

    def _set_hidden(self, wid, hidden):
        if hidden:
            self.hidden_ids.add(wid)
        else:
            self.hidden_ids.discard(wid)
        self._update_card_badge(wid)
        if wid == self._detail_wid:
            self.detail_hide_btn.set_label("Mostrar de nuevo" if hidden else "Ocultar")

    def on_unsubscribe_clicked(self, button):
        ids = self.get_selected_ids()
        if not ids:
            self.status_label.set_text("Selecciona uno o mas wallpapers primero")
            return
        self._unsubscribe_ids(ids)

    def _unsubscribe_ids(self, ids):
        titles = [self.items_by_id.get(wid, {}).get("title", wid) for wid in ids]
        used_on = sorted({mon for mon, vid in self.assignments.items() if vid in ids})
        warning = f"\n\nAviso: hay pantallas usando alguno de estos: {', '.join(used_on)}." if used_on else ""
        names = ", ".join(titles) if len(titles) <= 3 else f"{len(titles)} wallpapers"

        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
            text="Desuscribirse y borrar" + (" este wallpaper" if len(ids) == 1 else f" {len(ids)} wallpapers"),
        )
        dialog.format_secondary_text(
            f"Se borrara el contenido local de: {names}.{warning}\n\n"
            "Esto NO desuscribe tu cuenta real de Steam (el login anonimo que usa la "
            "descarga no puede hacerlo). Si no quieres que Steam los vuelva a "
            "descargar mas adelante, abrelos en Steam y pulsa 'Unsubscribe' alli con tu cuenta."
        )
        dialog.add_buttons(
            "Cancelar", Gtk.ResponseType.CANCEL,
            "Solo borrar local", Gtk.ResponseType.OK,
            "Borrar y abrir en Steam", Gtk.ResponseType.APPLY,
        )
        response = dialog.run()
        dialog.destroy()

        if response not in (Gtk.ResponseType.OK, Gtk.ResponseType.APPLY):
            return

        for wid in ids:
            unsubscribe_workshop_item(wid)
            self.hidden_ids.discard(wid)
            self.favorite_ids.discard(wid)
        save_hidden_ids(self.hidden_ids)
        save_favorite_ids(self.favorite_ids)
        self.on_refresh_clicked()
        self.status_label.set_text(f"Borrado(s) localmente: {len(ids)} wallpaper(s)")

        if response == Gtk.ResponseType.APPLY:
            for wid in ids:
                open_in_steam(wid)

    # -- Panel de detalle ------------------------------------------------------

    def on_selection_changed(self, flowbox):
        ids = self.get_selected_ids()
        if len(ids) == 1:
            self.selection_bar_revealer.set_reveal_child(False)
            self._update_detail_panel(ids[0])
            self.status_label.set_text(f"{len(self.all_items)} wallpapers")
        else:
            self.detail_revealer.set_reveal_child(False)
            self._detail_wid = None
            if len(ids) > 1:
                self.selection_count_label.set_text(f"{len(ids)} seleccionados")
                self.selection_bar_revealer.set_reveal_child(True)
                self.status_label.set_text(f"{len(self.all_items)} wallpapers · {len(ids)} seleccionados")
            else:
                self.selection_bar_revealer.set_reveal_child(False)
                self.status_label.set_text(f"{len(self.all_items)} wallpapers")

    def _format_date(self, mtime):
        if not mtime:
            return "-"
        try:
            return datetime.datetime.fromtimestamp(mtime).strftime("%d/%m/%Y")
        except Exception:
            return "-"

    def _update_detail_panel(self, wid):
        item = self.items_by_id.get(wid)
        if not item:
            self.detail_revealer.set_reveal_child(False)
            return
        self._detail_wid = wid

        big = None
        if item.get("preview_path") and os.path.isfile(item["preview_path"]):
            try:
                big = GdkPixbuf.Pixbuf.new_from_file_at_scale(item["preview_path"], 340, 191, True)
            except Exception:
                big = None
        shown_pb = big or item.get("pixbuf") or self.placeholder_pixbuf
        self.detail_image.set_from_pixbuf(shown_pb)
        self.detail_image.set_animation_path(item.get("preview_path"))

        # Tinte ambiental dinámico en la barra superior del panel de detalle
        is_light = THEME_PRESETS.get(self.theme_name, THEME_PRESETS[DEFAULT_THEME])["light"]
        dom = extract_dominant_color(shown_pb, is_light_theme=is_light)
        if dom:
            self._detail_accent_provider.load_from_data(
                f".wpe-detail-accent-bar {{ background-color: {dom}; }}".encode("utf-8")
            )
        else:
            self._detail_accent_provider.load_from_data(b"")

        self.detail_title.set_text(item["title"])

        self.detail_heart.handler_block_by_func(self._on_detail_heart_toggled)
        self.detail_heart.set_active(wid in self.favorite_ids)
        self.detail_heart.handler_unblock_by_func(self._on_detail_heart_toggled)
        self._update_detail_heart_icon()

        self.detail_assign_btn.set_label(f"Asignar a {self.target_monitor}")
        self.detail_hide_btn.set_label("Mostrar de nuevo" if wid in self.hidden_ids else "Ocultar")
        self.detail_repair_btn.set_visible(wid in self.known_bad)

        for child in list(self.detail_info_grid.get_children()):
            self.detail_info_grid.remove(child)
        rows = [
            ("Tipo", (item.get("type") or "Desconocido") + (" (preset)" if item.get("preset") else "")),
            ("Compatibilidad", (lambda c: f"{c[1]}. {c[2]}")(self._compat_for(wid))),
            ("Categorias", ", ".join(item.get("tags", [])[:4]) or "-"),
            ("Clasificacion", item.get("rating") or "Desconocido"),
            ("Anadido", self._format_date(item.get("mtime"))),
        ]
        for i, (label, value) in enumerate(rows):
            l1 = Gtk.Label(label=label, xalign=0, yalign=0)
            l1.get_style_context().add_class("dim-label")
            l2 = Gtk.Label(label=value, xalign=0)
            l2.set_line_wrap(True)
            l2.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            # Ancho natural mínimo: que se parta en líneas dentro del panel en vez de ensancharlo
            l2.set_max_width_chars(1)
            l2.set_hexpand(True)
            self.detail_info_grid.attach(l1, 0, i, 1, 1)
            self.detail_info_grid.attach(l2, 1, i, 1, 1)
        self.detail_info_grid.show_all()

        for child in list(self.detail_tags_box.get_children()):
            self.detail_tags_box.remove(child)
        active_tags = set(self.filters_btn.get_selected_tags())
        for tag in item.get("tags", []):
            chip = Gtk.Button(label=f"#{tag}")
            chip.get_style_context().add_class("wpe-tag-chip")
            if tag in active_tags:
                chip.get_style_context().add_class("wpe-filter-chip")
            chip.set_tooltip_text(f"Filtrar biblioteca por «{tag}»")
            chip.connect("clicked", self._on_detail_tag_clicked, tag)
            self.detail_tags_box.add(chip)
        self.detail_tags_box.show_all()

        self.detail_revealer.set_reveal_child(True)

    def _on_detail_tag_clicked(self, _btn, tag):
        active = tag in self.filters_btn.get_selected_tags()
        self.filters_btn.set_tag_active(tag, not active)
        self._toast(
            f"Filtro quitado: #{tag}" if active else f"Filtrando por #{tag}",
            "system-search-symbolic",
            duration_ms=1800,
        )
        if self._detail_wid:
            self._update_detail_panel(self._detail_wid)

    def _update_detail_heart_icon(self):
        icon = "starred-symbolic" if self.detail_heart.get_active() else "non-starred-symbolic"
        self.detail_heart.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))

    def _on_detail_heart_toggled(self, btn):
        if not self._detail_wid:
            return
        self.on_card_favorite_toggled(self._detail_wid, btn.get_active())
        card = self.cards.get(self._detail_wid)
        if card:
            card.set_favorite(btn.get_active())
        self._update_detail_heart_icon()

    def _on_detail_assign_clicked(self, button):
        if self._detail_wid:
            self.assign_and_apply(self._detail_wid)

    def _on_detail_preview_clicked(self, button):
        if self._detail_wid:
            self.show_preview(self._detail_wid)

    def _on_detail_add_rotation(self, button):
        if self._detail_wid:
            self.add_to_rotation(self._detail_wid, self.target_monitor)

    def _on_detail_customize_clicked(self, button):
        if not self._detail_wid:
            return
        wid = self._detail_wid
        item = self.items_by_id.get(wid, {})
        dialog = PropertiesDialog(self, wid, item.get("title", wid), on_saved=self._on_properties_saved)
        dialog.run_and_handle()

    def _on_properties_saved(self, wid):
        screens = [mon for mon, vid in self.assignments.items() if vid == wid]
        for mon in screens:
            self._reapply_current(mon)
        if screens:
            self.status_label.set_text(f"Propiedades guardadas, reaplicado en: {', '.join(screens)}")
        else:
            self.status_label.set_text("Propiedades guardadas (se aplicaran la proxima vez que asignes este wallpaper)")

    def _on_detail_repair_clicked(self, button):
        if not self._detail_wid:
            return
        wid = self._detail_wid
        self.status_label.set_text("Intentando reparar...")
        while Gtk.events_pending():
            Gtk.main_iteration()

        ok, msg = attempt_repair(wid)
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True,
            message_type=Gtk.MessageType.INFO if ok else Gtk.MessageType.WARNING,
            text="Reparado" if ok else "No se pudo reparar",
        )
        dialog.format_secondary_text(msg)
        dialog.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        dialog.run()
        dialog.destroy()

        if ok:
            self._remove_known_bad(wid)
            self._update_card_badge(wid)
            self.detail_repair_btn.set_visible(False)
            self.status_label.set_text(f"Reparado: {msg}")
            self._toast("Wallpaper reparado correctamente", "emblem-ok-symbolic")

    def _remove_known_bad(self, wid):
        if wid not in self.known_bad:
            return
        self.known_bad.pop(wid, None)
        compat.clear(wid)
        self.compat_history.pop(wid, None)
        try:
            atomic_write_json(KNOWN_BAD_FILE, self.known_bad)
        except Exception:
            pass

    def on_repair_all_clicked(self, button):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
            text="Reparar toda la biblioteca",
        )
        dialog.format_secondary_text(
            "Revisa todos los wallpapers descargados en busca de la incompatibilidad "
            "conocida de 'padding' en objetos de texto (la que hacia crashear a "
            "linux-wallpaperengine) y la corrige automaticamente. Cada scene.pkg "
            "modificado se respalda antes como scene.pkg.bak_original. Puede tardar "
            "un rato si tienes muchos wallpapers descargados."
        )
        dialog.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Reparar", Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return

        self.status_label.set_text("Reparando biblioteca... 0%")
        threading.Thread(target=self._repair_all_thread, daemon=True).start()

    def _repair_all_thread(self):
        def progress(i, total, wid):
            pct = int(100 * i / total) if total else 100
            GLib.idle_add(self.status_label.set_text, f"Reparando biblioteca... {pct}% ({i}/{total})")

        repaired, total = attempt_repair_all(progress_callback=progress)
        GLib.idle_add(self._on_repair_all_done, repaired, total)

    def _on_repair_all_done(self, repaired, total):
        for wid in repaired:
            self._remove_known_bad(wid)
            self._update_card_badge(wid)

        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.INFO,
            text="Reparacion de biblioteca completada",
        )
        if repaired:
            names = ", ".join(self.items_by_id.get(w, {}).get("title", w) for w in repaired)
            dialog.format_secondary_text(f"Reparados {len(repaired)} de {total} wallpapers revisados:\n{names}")
        else:
            dialog.format_secondary_text(f"Revisados {total} wallpapers, ninguno tenia esta incompatibilidad.")
        dialog.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        dialog.run()
        dialog.destroy()

        self.status_label.set_text(f"Biblioteca revisada: {len(repaired)}/{total} reparados")
        return False

    def _on_detail_hide_clicked(self, button):
        if not self._detail_wid:
            return
        wid = self._detail_wid
        now_hidden = wid not in self.hidden_ids
        self._set_hidden(wid, now_hidden)
        save_hidden_ids(self.hidden_ids)
        self._update_sidebar_counts()
        self.flowbox.invalidate_filter()
        self._refresh_filter_state()
        self._toast("Wallpaper ocultado" if now_hidden else "Wallpaper visible de nuevo",
                    "view-conceal-symbolic" if now_hidden else "view-reveal-symbolic")

    def _on_detail_unsub_clicked(self, button):
        if self._detail_wid:
            self._unsubscribe_ids([self._detail_wid])

    # -- Vista previa grande y menu contextual --------------------------------

    def show_preview(self, wid):
        item = self.items_by_id.get(wid)
        if not item:
            return

        dialog = Gtk.Dialog(title=item["title"], transient_for=self, modal=True)
        dialog.set_default_size(720, 500)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)

        pixbuf = item.get("pixbuf")
        preview_path = item.get("preview_path")
        big_pixbuf = None
        if preview_path and os.path.isfile(preview_path):
            try:
                big_pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(preview_path, 680, 382, True)
            except Exception:
                big_pixbuf = None
        image = RoundedImage(big_pixbuf or pixbuf, width=680, height=382, radius=12)
        if preview_path:
            image.set_animation_path(preview_path)
            image.start_animation()
        box.add(image)

        info_parts = [item["type"], item["rating"]] + item.get("tags", [])[:4]
        info_label = Gtk.Label(label=" · ".join(p for p in info_parts if p and p != "Desconocido"))
        info_label.get_style_context().add_class("dim-label")
        box.add(info_label)

        assign_btn = icon_button(f"Asignar a {self.target_monitor}", "emblem-ok-symbolic")
        assign_btn.get_style_context().add_class("suggested-action")
        assign_btn.connect("clicked", lambda *_: (self.assign_and_apply(wid), dialog.destroy()))
        box.add(assign_btn)

        live_btn = icon_button(f"Probar en ventana ({PREVIEW_SECONDS} s)", "media-playback-start-symbolic")
        live_btn.connect("clicked", lambda *_: (self.start_live_preview(wid), dialog.destroy()))
        box.add(live_btn)

        dialog.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def start_live_preview(self, wid):
        """Prueba el wallpaper en una ventana propia (se cierra sola); no cambia el escritorio."""
        title = self.items_by_id.get(wid, {}).get("title", wid)
        if not self._allow_web_for(wid):
            return

        def done(ok, message):
            def update():
                self._refresh_compat()
                if ok:
                    self.status_label.set_text(f"Prueba de {title}: {message}")
                else:
                    self.status_label.set_text(f"{title} falló en la prueba: {message[:300]}")
                    dialogs.show_preview_failure(self, title, message)
                return False
            GLib.idle_add(update)

        error = self.live_preview.start(wid, done)
        if error:
            self.status_label.set_text(f"No se pudo probar {title}: {error}")
        else:
            self.status_label.set_text(
                f"Probando {title} en una ventana ({PREVIEW_SECONDS} s); no se cambia el escritorio. "
                f"Cierra la ventana cuando quieras.")

    def _on_detail_live_preview(self, button):
        children = self.flowbox.get_selected_children()
        if children:
            self.start_live_preview(children[0].get_child().wid)
        else:
            self.status_label.set_text("Selecciona un wallpaper primero")

    def show_context_menu(self, card, event, wid):
        menu = Gtk.Menu()

        for mon in self.monitors:
            mi = Gtk.MenuItem(label=f"Asignar a {mon}")
            mi.connect("activate", lambda _mi, m=mon: self.assign_and_apply(wid, monitor=m))
            menu.append(mi)

        menu.append(Gtk.SeparatorMenuItem())

        fav_item = Gtk.CheckMenuItem(label="Favorito")
        fav_item.set_active(wid in self.favorite_ids)
        fav_item.connect("toggled", lambda mi: card.heart_btn.set_active(mi.get_active()))
        menu.append(fav_item)

        live_item = Gtk.MenuItem(label="Probar en ventana")
        live_item.connect("activate", lambda *_: self.start_live_preview(wid))
        menu.append(live_item)

        preview_item = Gtk.MenuItem(label="Vista previa")
        preview_item.connect("activate", lambda *_: self.show_preview(wid))
        menu.append(preview_item)

        menu.append(Gtk.SeparatorMenuItem())

        rotation_item = Gtk.MenuItem(label=f"Anadir a rotacion ({self.target_monitor})")
        rotation_item.connect("activate", lambda *_: self.add_to_rotation(wid, self.target_monitor))
        menu.append(rotation_item)

        hide_item = Gtk.MenuItem(label="Mostrar de nuevo" if wid in self.hidden_ids else "Ocultar")
        hide_item.connect("activate", lambda *_: self._toggle_hidden_single(wid))
        menu.append(hide_item)

        menu.append(Gtk.SeparatorMenuItem())

        unsub_item = Gtk.MenuItem(label="Desuscribirse")
        unsub_item.connect("activate", lambda *_: self._unsubscribe_ids([wid]))
        menu.append(unsub_item)

        menu.show_all()
        if event is not None:
            menu.popup_at_pointer(event)
        else:
            menu.popup_at_widget(card.menu_btn, Gdk.Gravity.SOUTH_EAST, Gdk.Gravity.NORTH_EAST, None)

    def _toggle_hidden_single(self, wid):
        now_hidden = wid not in self.hidden_ids
        self._set_hidden(wid, now_hidden)
        save_hidden_ids(self.hidden_ids)
        self._update_sidebar_counts()
        self.flowbox.invalidate_filter()
        self._refresh_filter_state()
        self._toast("Wallpaper ocultado" if now_hidden else "Wallpaper visible de nuevo",
                    "view-conceal-symbolic" if now_hidden else "view-reveal-symbolic")

    def add_to_rotation(self, wid, monitor):
        playlists = load_playlists()
        data = playlists.setdefault(monitor, {"enabled": False, "interval_minutes": 30, "items": [], "current_index": 0, "last_switch": 0})
        if wid not in data.get("items", []):
            data.setdefault("items", []).append(wid)
            save_playlists(playlists)
            self.status_label.set_text(f"Anadido a la rotacion de {monitor}")
            self._toast(f"Añadido a la rotación de {monitor}", "media-playlist-repeat-symbolic")
        else:
            self.status_label.set_text("Ya estaba en la rotacion de esa pantalla")
            self._toast(f"Ya estaba en la rotación de {monitor}", "dialog-information-symbolic")

    # -- Ventanas secundarias --------------------------------------------------

    def _open_profiles(self, _button=None):
        dialogs.open_profiles(self)

    def _open_repairs(self, _button=None):
        dialogs.open_repairs(self)

    def _open_cleanup(self, _button=None):
        dialogs.open_cleanup(self)

    def _open_diagnostics(self, _button=None):
        dialogs.open_diagnostics(self)

    def _open_health_check(self, _button=None):
        dialogs.open_health_check(self)

    def _open_stage_characters(self, _button=None):
        """Ventana para descargar y quitar los personajes del wallpaper Nikke Stage."""
        existing = getattr(self, "stage_window", None)
        if existing is not None:
            existing.present()
            return
        self.stage_window = StageCharactersWindow(on_done=self.on_refresh_clicked)
        self.stage_window.connect("destroy", lambda *_: setattr(self, "stage_window", None))

    def on_open_workshop_browser(self, button):
        if self.workshop_window is None or not self.workshop_window.get_visible():
            self.workshop_window = WorkshopBrowserWindow(on_downloaded=self.on_refresh_clicked)
            self.workshop_window.show_all()
        else:
            self.workshop_window.present()

    def on_open_playlist_window(self, button):
        if self.playlist_window is None or not self.playlist_window.get_visible():
            self.playlist_window = PlaylistWindow(self.monitors, self.all_items, on_saved=self.on_refresh_clicked)
            self.playlist_window.show_all()
        else:
            self.playlist_window.present()

    def on_open_settings(self, button):
        dialog = Gtk.Dialog(title="Ajustes y apariencia", transient_for=self, modal=True)
        dialog.set_default_size(430, -1)
        box = dialog.get_content_area()
        box.set_border_width(16)
        box.set_spacing(10)

        app_hdr = Gtk.Label(label="APARIENCIA", xalign=0)
        app_hdr.get_style_context().add_class("wpe-detail-section-title")
        box.add(app_hdr)

        theme_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        theme_row.pack_start(Gtk.Label(label="Tema:", xalign=0), False, False, 0)
        theme_combo = Gtk.ComboBoxText()
        theme_keys = list(THEME_PRESETS.keys())
        for key in theme_keys:
            theme_combo.append(key, THEME_PRESETS[key]["label"])
        theme_combo.set_active_id(self.theme_name)
        theme_combo.connect("changed", lambda c: c.get_active_id() and self._set_theme(c.get_active_id()))
        theme_row.pack_start(theme_combo, True, True, 0)
        box.add(theme_row)

        accent_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        accent_row.pack_start(Gtk.Label(label="Color de acento:", xalign=0), False, False, 0)
        accent_combo = Gtk.ComboBoxText()
        accent_combo.append("preset", "Del tema")
        accent_combo.append("auto", "Automático del fondo activo")
        accent_combo.append("custom", "Personalizado")
        accent_combo.set_active_id(self.accent_mode)
        accent_row.pack_start(accent_combo, True, True, 0)

        color_btn = Gtk.ColorButton()
        rgba = Gdk.RGBA()
        if not rgba.parse(self.custom_accent or "#7c6cf0"):
            rgba.parse("#7c6cf0")
        color_btn.set_rgba(rgba)
        color_btn.set_sensitive(self.accent_mode == "custom")
        color_btn.set_tooltip_text("Elegir color de acento personalizado")

        def on_accent_mode_changed(c):
            mode = c.get_active_id() or "preset"
            color_btn.set_sensitive(mode == "custom")
            self._set_theme(self.theme_name, accent_mode=mode)

        def on_color_picked(btn):
            r = btn.get_rgba()
            hex_c = f"#{int(round(r.red * 255)):02x}{int(round(r.green * 255)):02x}{int(round(r.blue * 255)):02x}"
            accent_combo.set_active_id("custom")
            self._set_theme(self.theme_name, accent_mode="custom", custom_accent=hex_c)

        accent_combo.connect("changed", on_accent_mode_changed)
        color_btn.connect("color-set", on_color_picked)
        accent_row.pack_start(color_btn, False, False, 0)
        box.add(accent_row)

        density_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        density_row.pack_start(Gtk.Label(label="Estilo de bordes:", xalign=0), False, False, 0)
        density_combo = Gtk.ComboBoxText()
        density_combo.append("rounded", "Suaves (redondeados)")
        density_combo.append("compact", "Compactos")
        density_combo.set_active_id(self.style_density)
        density_combo.connect(
            "changed",
            lambda c: c.get_active_id() and self._set_theme(self.theme_name, style_density=c.get_active_id()),
        )
        density_row.pack_start(density_combo, True, True, 0)
        box.add(density_row)

        box.add(Gtk.Separator())

        auto_hdr = Gtk.Label(label="PAUSA INTELIGENTE Y AUTOMATIZACIONES", xalign=0)
        auto_hdr.get_style_context().add_class("wpe-detail-section-title")
        box.add(auto_hdr)

        sp_settings = fullscreen_pause.load_smart_pause_settings()
        sp_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sp_card.get_style_context().add_class("wpe-section-card")

        def add_sp_switch(key, label_text, tooltip):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            lbl = Gtk.Label(label=label_text, xalign=0)
            lbl.set_tooltip_text(tooltip)
            sw = Gtk.Switch()
            sw.set_active(bool(sp_settings.get(key, False)))
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_tooltip_text(tooltip)

            def on_toggled(widget, _param, k=key):
                active = widget.get_active()
                fullscreen_pause.save_smart_pause_settings({k: active})
                if active:
                    fullscreen_pause.ensure_daemon_running()

            sw.connect("notify::active", on_toggled)
            row.pack_start(lbl, True, True, 0)
            row.pack_end(sw, False, False, 0)
            sp_card.pack_start(row, False, False, 0)
            return sw

        add_sp_switch(
            "pause_on_fullscreen",
            "Pausar con ventanas a pantalla completa",
            "Congela el motor (0% GPU/CPU) cuando hay una app o vídeo a pantalla completa",
        )
        add_sp_switch(
            "pause_on_games",
            "Pausar automáticamente al jugar (Steam / Proton / juegos)",
            "Detecta juegos activos incluso en modo ventana sin bordes y pausa todas las pantallas",
        )
        add_sp_switch(
            "pause_on_battery",
            "Pausar al usar batería",
            "Ahorra energía congelando los fondos mientras el portátil está desenchufado",
        )
        add_sp_switch(
            "pause_all_screens",
            "Pausar todas las pantallas al abrir pantalla completa",
            "Si tienes varios monitores, pausa todos los fondos aunque solo uno esté a pantalla completa",
        )

        sp_state = fullscreen_pause.load_smart_pause_state()
        reason_map = {
            "game": "juego activo" + (f" ({', '.join(sp_state.get('games', []))})" if sp_state.get("games") else ""),
            "fullscreen": "pantalla completa",
            "battery": "modo batería",
        }
        if sp_state.get("paused_screens") and sp_state.get("reason"):
            sp_status_txt = (
                f"Estado actual: ⏸ Pausado por {reason_map.get(sp_state['reason'], sp_state['reason'])} "
                f"({', '.join(sp_state['paused_screens'])})"
            )
        else:
            sp_status_txt = "Estado actual: ▶ En ejecución normal"
        sp_status_lbl = Gtk.Label(label=sp_status_txt, xalign=0)
        sp_status_lbl.set_line_wrap(True)
        sp_status_lbl.get_style_context().add_class("dim-label")
        sp_card.pack_start(sp_status_lbl, False, False, 0)
        box.add(sp_card)

        auto_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dn_btn = icon_button("Programación Día / Noche...", "weather-clear-night-symbolic")
        dn_btn.connect("clicked", lambda *_: (dialog.destroy(), self.on_open_playlist_window(None)))
        hc_btn = icon_button("Comprobar fondos nuevos...", "system-search-symbolic")
        hc_btn.connect("clicked", lambda *_: (dialog.destroy(), self._open_health_check()))
        auto_actions.pack_start(dn_btn, True, True, 0)
        auto_actions.pack_start(hc_btn, True, True, 0)
        box.add(auto_actions)

        box.add(Gtk.Separator())

        lib_hdr = Gtk.Label(label="BIBLIOTECA Y PRIVACIDAD", xalign=0)
        lib_hdr.get_style_context().add_class("wpe-detail-section-title")
        box.add(lib_hdr)

        info = Gtk.Label(xalign=0)
        info.set_line_wrap(True)
        info.set_markup(
            f"Biblioteca de Steam: {GLib.markup_escape_text(STEAM_LIB)}\n"
            f"Cache de miniaturas: {GLib.markup_escape_text(CACHE_DIR)}\n\n"
            "Para cambiar la biblioteca de Steam o la API key de Steam, edita\n"
            "<tt>~/.config/wallpaperengine-picker/config.json</tt>"
        )
        box.add(info)

        pw_label = "Cambiar o quitar PIN de Ocultos..." if has_hidden_password() else "Proteger 'Ocultos' con PIN..."
        pw_btn = icon_button(pw_label, "dialog-password-symbolic")
        pw_btn.connect("clicked", lambda *_: (dialog.destroy(), self._manage_hidden_password()))
        box.add(pw_btn)

        dialog.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def _manage_hidden_password(self):
        return dialogs.manage_pin(self)

    def on_refresh_clicked(self, *args):
        self.status_label.set_text("Actualizando lista de wallpapers...")
        self.populate()

    # -- Atajos de teclado y persistencia de estado ---------------------------

    def on_key_press(self, widget, event):
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and event.keyval in (Gdk.KEY_f, Gdk.KEY_k):
            self.search_entry.grab_focus()
            return True
        if event.keyval == Gdk.KEY_Escape and self.search_entry.get_text():
            self.search_entry.set_text("")
            return True
        if event.keyval == Gdk.KEY_Delete:
            self.on_toggle_hidden_clicked(None)
            return True
        return False

    def save_current_ui_state(self):
        save_ui_state({
            "tab": self.current_tab,
            "sort": self.sort_combo.get_active_text(),
            "ratings": self.filters_btn.get_selected_ratings(),
            "types": self.filters_btn.get_selected_types(),
            "target_monitor": self.target_monitor,
            "theme": self.theme_name,
            "accent_mode": self.accent_mode,
            "custom_accent": self.custom_accent,
            "style_density": self.style_density,
            "card_size": self.card_size_key,
            "showcase_mode": self.showcase_mode,
        })

    def on_destroy(self, widget):
        self.live_preview.stop()
        for tid in list(self._applying_timeouts.values()):
            try:
                GLib.source_remove(tid)
            except Exception:
                pass
        self._applying_timeouts.clear()
        GLib.source_remove(self._apply_poll)
        GLib.source_remove(self._monitor_poll)
        self.save_current_ui_state()


def main():
    ui_state = load_ui_state()
    theme = ui_state.get("theme") if ui_state.get("theme") in THEME_PRESETS else DEFAULT_THEME
    accent = ui_state.get("custom_accent") if ui_state.get("accent_mode") == "custom" else None
    density = ui_state.get("style_density") if ui_state.get("style_density") in ("rounded", "compact") else "rounded"
    apply_css(theme, accent_hex=accent, style_density=density)
    win = PickerWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()
