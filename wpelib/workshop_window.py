"""Ventana de busqueda y descarga de wallpapers del Workshop de Steam via API.
Sidebar de filtros (etiquetas/clasificacion/popularidad) + cuadricula de
tarjetas (reutiliza WallpaperCard del panel principal) + panel de detalle a
la derecha, siguiendo el mismo lenguaje visual que la ventana principal."""
import threading
import os

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GdkPixbuf, GLib, Gdk

from .config import CONFIG, save_config, THUMB_SIZE, WORKSHOP_THUMB_CACHE, load_known_bad, load_favorite_ids, save_favorite_ids
from .steam_api import (
    SteamApiError, steam_api_search_multi, download_workshop_thumb,
    download_workshop_item_detailed, verify_workshop_download, format_size,
    KNOWN_TAGS, RATING_TAGS, POPULARITY_OPTIONS, is_already_downloaded,
    get_steam_username, set_steam_username, launch_steamcmd_login_terminal,
)
from .ui import (
    icon_button, open_in_steam, open_workshop_browse, CheckListButton, WallpaperCard,
    CARD_SIZES, DEFAULT_CARD_SIZE_KEY, RoundedImage, ToastOverlay, extract_dominant_color,
)
from .repair import attempt_repair


class WorkshopBrowserWindow(Gtk.Window):
    def __init__(self, on_downloaded):
        super().__init__(title="Buscar en el Workshop de Wallpaper Engine")
        self.set_default_size(1300, 820)
        self.on_downloaded = on_downloaded
        self.results = []
        self.cards = {}
        self.tags_by_id = {}
        self.rating_by_id = {}
        self.filesize_by_id = {}
        self.title_by_id = {}
        self.favorite_ids = load_favorite_ids()
        self.known_bad = load_known_bad()
        self.per_page = 50
        self.current_page = 1
        self.total_results = 0
        self.last_search = None
        self.page_cache = {}
        self.prefetching = set()
        self._search_generation = 0
        self._watch_timers = {}
        self.connect("destroy", self._cancel_searches)
        self._selected_wid = None
        self.card_size_key = DEFAULT_CARD_SIZE_KEY
        self.showcase_mode = False
        self._detail_accent_provider = Gtk.CssProvider()
        self.placeholder_pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, *THUMB_SIZE)
        self.placeholder_pixbuf.fill(0x262836ff)

        self.set_titlebar(self._build_headerbar())

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.toast_overlay = ToastOverlay(root)
        self.add(self.toast_overlay)

        root.pack_start(self._build_sidebar(), False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.set_border_width(12)
        root.pack_start(content, True, True, 0)

        self.flowbox = Gtk.FlowBox()
        self.flowbox.set_valign(Gtk.Align.START)
        self.flowbox.set_max_children_per_line(30)
        self.flowbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.flowbox.set_activate_on_single_click(False)
        self.flowbox.set_row_spacing(12)
        self.flowbox.set_column_spacing(12)
        self.flowbox.set_homogeneous(True)
        self.flowbox.connect("selected-children-changed", self.on_selection_changed)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_shadow_type(Gtk.ShadowType.IN)
        scrolled.add(self.flowbox)
        content.pack_start(scrolled, True, True, 0)

        content.pack_start(self._build_footer(), False, False, 0)

        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_buffer = self.log_view.get_buffer()
        log_scrolled = Gtk.ScrolledWindow()
        log_scrolled.set_size_request(-1, 110)
        log_scrolled.set_shadow_type(Gtk.ShadowType.IN)
        log_scrolled.add(self.log_view)
        self.log_expander = Gtk.Expander(label="Registro de descargas")
        self.log_expander.set_expanded(False)
        self.log_expander.add(log_scrolled)
        content.pack_start(self.log_expander, False, False, 0)

        self.detail_revealer = Gtk.Revealer()
        self.detail_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_LEFT)
        self.detail_revealer.set_transition_duration(180)
        self.detail_revealer.add(self._build_detail_panel())
        root.pack_start(self.detail_revealer, False, False, 0)

    # -- Construccion de la interfaz ------------------------------------------

    def _build_sidebar(self):
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sidebar.set_size_request(220, -1)
        sidebar.set_border_width(12)
        sidebar.get_style_context().add_class("wpe-sidebar")

        self.tag_filter = CheckListButton("Etiquetas", KNOWN_TAGS)
        sidebar.pack_start(self.tag_filter, False, False, 0)

        sidebar.pack_start(Gtk.Separator(), False, False, 8)
        rating_title = Gtk.Label(label="CLASIFICACION", xalign=0)
        rating_title.get_style_context().add_class("wpe-detail-section-title")
        sidebar.pack_start(rating_title, False, False, 0)

        self.rating_checks = {}
        for opt in RATING_TAGS:
            cb = Gtk.CheckButton(label=opt)
            cb.set_active(opt == "Everyone")
            sidebar.pack_start(cb, False, False, 0)
            self.rating_checks[opt] = cb

        sidebar.pack_start(Gtk.Separator(), False, False, 8)
        pop_title = Gtk.Label(label="POPULARIDAD", xalign=0)
        pop_title.get_style_context().add_class("wpe-detail-section-title")
        sidebar.pack_start(pop_title, False, False, 0)

        self.popularity_radios = {}
        first = None
        for option in POPULARITY_OPTIONS:
            rb = (
                Gtk.RadioButton.new_with_label_from_widget(first, option)
                if first else Gtk.RadioButton.new_with_label(None, option)
            )
            if first is None:
                first = rb
            rb.set_active(option == "Mas votados (todo el tiempo)")
            sidebar.pack_start(rb, False, False, 0)
            self.popularity_radios[option] = rb

        sidebar.pack_start(Gtk.Box(), True, True, 0)

        sidebar.pack_start(Gtk.Separator(), False, False, 6)
        self.account_btn = icon_button("Cuenta Steam", "avatar-default-symbolic")
        self.account_btn.set_tooltip_text(
            "Configura tu usuario de Steam para descargar fondos en 1 clic con steamcmd"
        )
        self.account_btn.connect("clicked", lambda *_: self._open_steam_account_dialog())
        sidebar.pack_start(self.account_btn, False, False, 0)
        self._update_account_btn_label()
        return sidebar

    def _update_account_btn_label(self):
        user = get_steam_username()
        if hasattr(self, "account_btn"):
            self.account_btn.set_label(f"Steam: {user}" if user else "Configurar cuenta Steam")

    def _build_headerbar(self):
        hb = Gtk.HeaderBar()
        hb.set_show_close_button(True)
        hb.get_style_context().add_class("wpe-headerbar")

        brand = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title = Gtk.Label(label="Workshop", xalign=0)
        title.get_style_context().add_class("title")
        self.page_label = Gtk.Label(label="Steam Workshop", xalign=0)
        self.page_label.get_style_context().add_class("subtitle")
        brand.pack_start(title, False, False, 0)
        brand.pack_start(self.page_label, False, False, 0)
        hb.pack_start(brand)

        search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Buscar en el Workshop... (Enter)")
        self.search_entry.get_style_context().add_class("wpe-search-big")
        self.search_entry.set_size_request(320, -1)
        self.search_entry.connect("activate", self.on_search_clicked)
        search_box.pack_start(self.search_entry, True, True, 0)

        search_btn = Gtk.Button()
        search_btn.set_image(Gtk.Image.new_from_icon_name("system-search-symbolic", Gtk.IconSize.BUTTON))
        search_btn.set_tooltip_text("Buscar")
        search_btn.get_style_context().add_class("suggested-action")
        search_btn.connect("clicked", self.on_search_clicked)
        search_box.pack_start(search_btn, False, False, 0)
        hb.set_custom_title(search_box)

        # Derecha: paginación + escaparate + tamaño S/M/L
        pager = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        pager.get_style_context().add_class("linked")
        self.prev_btn = Gtk.Button()
        self.prev_btn.set_image(Gtk.Image.new_from_icon_name("go-previous-symbolic", Gtk.IconSize.BUTTON))
        self.prev_btn.set_tooltip_text("Pagina anterior")
        self.prev_btn.connect("clicked", self.on_prev_page)
        self.prev_btn.set_sensitive(False)
        pager.pack_start(self.prev_btn, False, False, 0)

        self.next_btn = Gtk.Button()
        self.next_btn.set_image(Gtk.Image.new_from_icon_name("go-next-symbolic", Gtk.IconSize.BUTTON))
        self.next_btn.set_tooltip_text("Pagina siguiente")
        self.next_btn.connect("clicked", self.on_next_page)
        self.next_btn.set_sensitive(False)
        pager.pack_start(self.next_btn, False, False, 0)
        hb.pack_end(pager)

        showcase_btn = Gtk.ToggleButton()
        showcase_btn.set_image(Gtk.Image.new_from_icon_name("view-grid-symbolic", Gtk.IconSize.BUTTON))
        showcase_btn.get_style_context().add_class("wpe-showcase-btn")
        showcase_btn.set_tooltip_text("Modo escaparate (solo portadas)")
        showcase_btn.connect("toggled", self._on_showcase_toggled)
        hb.pack_end(showcase_btn)

        zoom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        zoom_box.get_style_context().add_class("linked")
        first_z = None
        for key in ("S", "M", "L"):
            zbtn = (Gtk.RadioButton.new_with_label_from_widget(first_z, key)
                    if first_z else Gtk.RadioButton.new_with_label(None, key))
            if first_z is None:
                first_z = zbtn
            zbtn.set_mode(False)
            zbtn.get_style_context().add_class("wpe-zoom-btn")
            zbtn.set_active(key == self.card_size_key)
            zbtn.connect("toggled", self._on_zoom_toggled, key)
            zoom_box.pack_start(zbtn, False, False, 0)
        hb.pack_end(zoom_box)

        return hb

    def _on_zoom_toggled(self, btn, key):
        if not btn.get_active() or key not in CARD_SIZES:
            return
        self.card_size_key = key
        w, h = CARD_SIZES[key]
        for card in self.cards.values():
            card.set_card_size(w, h)

    def _on_showcase_toggled(self, btn):
        self.showcase_mode = bool(btn.get_active())
        sp = 8 if self.showcase_mode else 12
        self.flowbox.set_row_spacing(sp)
        self.flowbox.set_column_spacing(sp)
        for card in self.cards.values():
            card.set_showcase_mode(self.showcase_mode)

    def _build_footer(self):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.status_label = Gtk.Label(label="Escribe algo y pulsa buscar, o busca directamente para ver los mas votados.")
        self.status_label.set_halign(Gtk.Align.START)
        self.status_label.get_style_context().add_class("dim-label")
        box.pack_start(self.status_label, True, True, 0)
        return box

    def _build_detail_panel(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_size_request(316, -1)
        outer.get_style_context().add_class("wpe-detail-panel")

        self.detail_accent_bar = Gtk.Box()
        self.detail_accent_bar.get_style_context().add_class("wpe-detail-accent-bar")
        self.detail_accent_bar.get_style_context().add_provider(
            self._detail_accent_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER
        )
        outer.pack_start(self.detail_accent_bar, False, False, 0)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        top_row.set_border_width(10)
        top_lbl = Gtk.Label(label="DETALLE WORKSHOP", xalign=0)
        top_lbl.get_style_context().add_class("wpe-detail-section-title")
        top_row.pack_start(top_lbl, True, True, 0)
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

        self.detail_image = RoundedImage(self.placeholder_pixbuf, width=284, height=160, radius=12)
        panel.pack_start(self.detail_image, False, False, 0)

        self.detail_title = Gtk.Label(xalign=0)
        self.detail_title.set_line_wrap(True)
        self.detail_title.set_max_width_chars(1)
        self.detail_title.get_style_context().add_class("wpe-detail-title")
        panel.pack_start(self.detail_title, False, False, 0)

        self.detail_download_btn = icon_button("Descargar", "emblem-downloads")
        self.detail_download_btn.get_style_context().add_class("suggested-action")
        self.detail_download_btn.connect("clicked", self._on_detail_download)
        panel.pack_start(self.detail_download_btn, False, False, 0)

        self.detail_open_steam_btn = icon_button("Abrir en Steam", "applications-internet")
        self.detail_open_steam_btn.connect("clicked", self._on_detail_open_steam)
        panel.pack_start(self.detail_open_steam_btn, False, False, 0)

        panel.pack_start(Gtk.Separator(), False, False, 4)

        info_title = Gtk.Label(label="INFORMACION", xalign=0)
        info_title.get_style_context().add_class("wpe-detail-section-title")
        panel.pack_start(info_title, False, False, 0)

        self.detail_info_grid = Gtk.Grid()
        self.detail_info_grid.set_row_spacing(5)
        self.detail_info_grid.set_column_spacing(10)
        panel.pack_start(self.detail_info_grid, False, False, 0)

        tags_title = Gtk.Label(label="ETIQUETAS", xalign=0)
        tags_title.get_style_context().add_class("wpe-detail-section-title")
        panel.pack_start(tags_title, False, False, 4)

        self.detail_tags_box = Gtk.FlowBox()
        self.detail_tags_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.detail_tags_box.set_max_children_per_line(4)
        self.detail_tags_box.set_min_children_per_line(1)
        self.detail_tags_box.set_row_spacing(4)
        self.detail_tags_box.set_column_spacing(4)
        panel.pack_start(self.detail_tags_box, False, False, 0)

        return outer

    # -- Filtros (sidebar) -----------------------------------------------------

    def get_selected_ratings(self):
        return [opt for opt, cb in self.rating_checks.items() if cb.get_active()]

    def get_selected_popularity(self):
        for option, rb in self.popularity_radios.items():
            if rb.get_active():
                return option
        return "Mas votados (todo el tiempo)"

    # -- API key ----------------------------------------------------------------

    OPEN_STEAM_RESPONSE = 100

    def get_api_key(self, search_text=""):
        key = CONFIG.get("steam_api_key")
        if key:
            return key
        dialog = Gtk.Dialog(title="Steam Web API Key requerida", transient_for=self, modal=True)
        dialog.add_buttons(
            "Abrir Workshop en Steam", self.OPEN_STEAM_RESPONSE,
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OK, Gtk.ResponseType.OK,
        )
        box = dialog.get_content_area()
        box.set_spacing(6)
        box.set_border_width(10)
        box.add(Gtk.Label(label=(
            "Genera una clave gratuita en:\nhttps://steamcommunity.com/dev/apikey\n"
            "(usa 'localhost' como dominio)\n\n"
            "O, si no quieres usar la API, abre el Workshop directamente en Steam\n"
            "para buscar y suscribirte alli."
        )))
        entry = Gtk.Entry()
        entry.set_visibility(False)
        entry.set_placeholder_text("Steam Web API Key")
        box.add(entry)
        dialog.show_all()
        response = dialog.run()
        key = entry.get_text().strip()
        dialog.destroy()

        if response == self.OPEN_STEAM_RESPONSE:
            open_workshop_browse(search_text)
            self.status_label.set_text(
                "Workshop abierto en Steam. Suscribete alli y luego pulsa "
                "'Actualizar' en la ventana principal."
            )
            return None
        if response == Gtk.ResponseType.OK and key:
            CONFIG["steam_api_key"] = key
            save_config(CONFIG)
            return key
        self.status_label.set_text(
            "Necesitas una API key para buscar en el Workshop (o usa 'Abrir Workshop en Steam')."
        )
        return None

    def append_log(self, text):
        if hasattr(self, "log_expander") and not self.log_expander.get_expanded():
            self.log_expander.set_expanded(True)
        end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, text)
        self.log_view.scroll_to_iter(self.log_buffer.get_end_iter(), 0, False, 0, 0)

    # -- Busqueda y paginacion ---------------------------------------------------

    def on_search_clicked(self, *args):
        query = self.search_entry.get_text().strip()
        api_key = self.get_api_key(search_text=query)
        if not api_key:
            return
        required_tags = self.tag_filter.get_selected()
        ratings = self.get_selected_ratings()
        popularity_choice = self.get_selected_popularity()
        query_type, days = POPULARITY_OPTIONS.get(popularity_choice, (0, None))
        if query and popularity_choice != "Mas votados (todo el tiempo)":
            self.status_label.set_text("Buscando (la popularidad por periodo se ignora al buscar por texto)...")

        self._search_generation += 1
        self.last_search = {
            "api_key": api_key, "query": query, "required_tags": required_tags,
            "ratings": ratings, "query_type": query_type, "days": days,
        }
        self.page_cache = {}
        self.prefetching = set()
        self.run_search(page=1)

    def run_search(self, page):
        if not self.last_search:
            return
        self.current_page = page

        if page in self.page_cache:
            total, results = self.page_cache[page]
            self._populate_results(total, results, page)
            return

        self.status_label.set_text(f"Buscando (pagina {page})...")
        for child in list(self.flowbox.get_children()):
            self.flowbox.remove(child)
        self.cards = {}
        self.tags_by_id.clear()
        self.rating_by_id.clear()
        self.prev_btn.set_sensitive(False)
        self.next_btn.set_sensitive(False)
        params = dict(self.last_search)
        threading.Thread(target=self._search_thread, args=(params, page, self._search_generation), daemon=True).start()

    def _search_thread(self, params, page, generation):
        try:
            total, results = steam_api_search_multi(
                params["api_key"], params["query"],
                required_tags=params["required_tags"], ratings=params["ratings"],
                query_type=params["query_type"], days=params["days"],
                page=page, per_page=self.per_page,
            )
        except SteamApiError as e:
            GLib.idle_add(self._search_error, generation, page, str(e))
            return
        GLib.idle_add(self._populate_results, total, results, page, generation)

    def _cancel_searches(self, *_args):
        self._search_generation += 1
        timers = getattr(self, "_watch_timers", None)
        if timers:
            for tid in list(timers.values()):
                try:
                    GLib.source_remove(tid)
                except Exception:
                    pass
            timers.clear()

    def _search_error(self, generation, page, message):
        if generation == self._search_generation and page == self.current_page:
            self.status_label.set_text(message)
        return False

    def _populate_results(self, total, results, page, generation=None):
        generation = self._search_generation if generation is None else generation
        if generation != self._search_generation:
            return False
        was_cached = page in self.page_cache
        self.page_cache[page] = (total, results)
        if page != self.current_page:
            return False
        self.results = results
        self.total_results = total

        for child in list(self.flowbox.get_children()):
            self.flowbox.remove(child)
        self.cards = {}

        for item in results:
            wid = item.get("publishedfileid", "")
            title = item.get("title", wid)
            preview_url = item.get("preview_url", "")
            item_tags = [t.get("tag", "") for t in item.get("tags", []) or []]
            self.tags_by_id[wid] = item_tags
            rating = next((r for r in RATING_TAGS if r in item_tags), "Desconocido")
            self.rating_by_id[wid] = rating
            self.filesize_by_id[wid] = item.get("file_size")
            self.title_by_id[wid] = title

            pixbuf = self.placeholder_pixbuf
            if preview_url:
                thumb_path = os.path.join(WORKSHOP_THUMB_CACHE, f"{wid}.png")
                if os.path.isfile(thumb_path):
                    try:
                        pixbuf = GdkPixbuf.Pixbuf.new_from_file(thumb_path)
                    except Exception:
                        pixbuf = self.placeholder_pixbuf

            subtitle_parts = [format_size(item.get("file_size"))]
            if item_tags:
                subtitle_parts.append(item_tags[0])
            subtitle = " · ".join(subtitle_parts)

            badge = None
            if wid in self.known_bad:
                badge = "⚠ Fallo conocido"
            elif is_already_downloaded(wid):
                badge = "Ya la tienes"

            card = WallpaperCard(
                wid, title, subtitle, pixbuf,
                favorite=wid in self.favorite_ids, badge=badge,
                card_size=CARD_SIZES.get(self.card_size_key, THUMB_SIZE),
                showcase=self.showcase_mode,
            )
            card.on_assign = self.start_download
            card.on_preview = self._select_wid
            card.on_toggle_favorite = self.on_card_favorite_toggled
            card.on_context_menu = self.show_context_menu
            self.flowbox.add(card)
            self.cards[wid] = card

        self.flowbox.show_all()
        threading.Thread(target=self._thumbs_thread, args=(results, page, generation), daemon=True).start()

        total_pages = max(1, -(-total // self.per_page)) if total else 1
        cached_note = " (precargada)" if was_cached else ""
        self.page_label.set_text(f"Pagina {page} de {total_pages} ({total} resultados)")
        self.prev_btn.set_sensitive(page > 1)
        self.next_btn.set_sensitive(page < total_pages)
        self.status_label.set_text(f"{len(results)} resultados en esta pagina{cached_note}")

        # Precarga la pagina siguiente en segundo plano (datos + miniaturas) para que
        # "Pagina siguiente" sea instantaneo cuando llegues a ella.
        if page < total_pages:
            self._prefetch_page(page + 1)
        return False

    def _thumbs_thread(self, results, page, generation):
        for item in results:
            if generation != self._search_generation or page != self.current_page:
                return
            wid = item.get("publishedfileid", "")
            url = item.get("preview_url")
            if url:
                path = download_workshop_thumb(wid, url)
                if path:
                    GLib.idle_add(self._set_thumb, wid, path, page, generation)

    def _set_thumb(self, wid, path, page, generation):
        if generation != self._search_generation or page != self.current_page:
            return False
        card = self.cards.get(wid)
        if card:
            try:
                card.set_pixbuf(GdkPixbuf.Pixbuf.new_from_file(path))
            except Exception:
                pass
        return False

    def _prefetch_page(self, page):
        if page in self.page_cache or page in self.prefetching or not self.last_search:
            return
        self.prefetching.add(page)
        params = dict(self.last_search)
        threading.Thread(target=self._prefetch_thread, args=(params, page, self._search_generation), daemon=True).start()

    def _prefetch_thread(self, params, page, generation):
        try:
            total, results = steam_api_search_multi(
                params["api_key"], params["query"],
                required_tags=params["required_tags"], ratings=params["ratings"],
                query_type=params["query_type"], days=params["days"],
                page=page, per_page=self.per_page,
            )
        except SteamApiError:
            GLib.idle_add(self._prefetch_failed, page, generation)
            return
        for item in results:
            if generation != self._search_generation:
                return
            wid = item.get("publishedfileid", "")
            preview_url = item.get("preview_url", "")
            if preview_url:
                download_workshop_thumb(wid, preview_url)
        GLib.idle_add(self._store_prefetched, page, total, results, generation)

    def _prefetch_failed(self, page, generation):
        if generation == self._search_generation:
            self.prefetching.discard(page)
        return False

    def _store_prefetched(self, page, total, results, generation):
        if generation != self._search_generation:
            return False
        self.page_cache[page] = (total, results)
        self.prefetching.discard(page)
        if page == self.current_page:
            self._populate_results(total, results, page, generation)
        return False

    def on_prev_page(self, button):
        if self.current_page > 1:
            self.run_search(self.current_page - 1)

    def on_next_page(self, button):
        self.run_search(self.current_page + 1)

    # -- Seleccion y panel de detalle --------------------------------------------

    def get_selected_ids(self):
        return [child.get_child().wid for child in self.flowbox.get_selected_children()]

    def on_selection_changed(self, flowbox):
        ids = self.get_selected_ids()
        if len(ids) == 1:
            self._select_wid(ids[0])
        else:
            self._selected_wid = None
            self.detail_revealer.set_reveal_child(False)
        for wid, card in self.cards.items():
            card.set_assigned(wid == self._selected_wid)

    def _select_wid(self, wid):
        self._selected_wid = wid
        card = self.cards.get(wid)
        if card:
            child = card.get_parent()
            if child and not child.is_selected():
                self.flowbox.select_child(child)
        self._update_detail_panel(wid)

    def _update_detail_panel(self, wid):
        title = self.title_by_id.get(wid, wid)
        card = self.cards.get(wid)
        pixbuf = card.image.get_pixbuf() if card else self.placeholder_pixbuf
        self.detail_image.set_from_pixbuf(pixbuf)
        dom = extract_dominant_color(pixbuf)
        if dom:
            self._detail_accent_provider.load_from_data(
                f".wpe-detail-accent-bar {{ background-color: {dom}; }}".encode("utf-8")
            )
        self.detail_title.set_text(title)

        for child in list(self.detail_info_grid.get_children()):
            self.detail_info_grid.remove(child)
        rows = [
            ("Tamano", format_size(self.filesize_by_id.get(wid))),
            ("Clasificacion", self.rating_by_id.get(wid, "Desconocido")),
            ("Ya la tienes", "Si" if is_already_downloaded(wid) else "No"),
        ]
        for i, (label, value) in enumerate(rows):
            l1 = Gtk.Label(label=label, xalign=0)
            l1.get_style_context().add_class("dim-label")
            l2 = Gtk.Label(label=str(value), xalign=0)
            l2.set_line_wrap(True)
            self.detail_info_grid.attach(l1, 0, i, 1, 1)
            self.detail_info_grid.attach(l2, 1, i, 1, 1)
        self.detail_info_grid.show_all()

        for child in list(self.detail_tags_box.get_children()):
            self.detail_tags_box.remove(child)
        for tag in self.tags_by_id.get(wid, []):
            chip = Gtk.Label(label=tag)
            chip.get_style_context().add_class("wpe-tag-chip")
            self.detail_tags_box.add(chip)
        self.detail_tags_box.show_all()

        self.detail_download_btn.set_sensitive(not is_already_downloaded(wid))
        self.detail_revealer.set_reveal_child(True)

    def on_card_favorite_toggled(self, wid, is_favorite):
        if is_favorite:
            self.favorite_ids.add(wid)
        else:
            self.favorite_ids.discard(wid)
        save_favorite_ids(self.favorite_ids)

    def show_context_menu(self, card, event, wid):
        menu = Gtk.Menu()

        dl_item = Gtk.MenuItem(label="Descargar")
        dl_item.connect("activate", lambda *_: self.start_download(wid))
        menu.append(dl_item)

        steam_item = Gtk.MenuItem(label="Ir a Steam")
        steam_item.connect("activate", lambda *_: self._open_in_steam(wid))
        menu.append(steam_item)

        menu.append(Gtk.SeparatorMenuItem())

        fav_item = Gtk.CheckMenuItem(label="Favorito")
        fav_item.set_active(wid in self.favorite_ids)
        fav_item.connect("toggled", lambda mi: card.heart_btn.set_active(mi.get_active()))
        menu.append(fav_item)

        menu.show_all()
        if event is not None:
            menu.popup_at_pointer(event)
        else:
            menu.popup_at_widget(card.menu_btn, Gdk.Gravity.SOUTH_EAST, Gdk.Gravity.NORTH_EAST, None)

    # -- Descarga y cuenta Steam -------------------------------------------------

    def _open_steam_account_dialog(self, pending_wid=None):
        dialog = Gtk.Dialog(title="Cuenta de Steam para descargas directas", transient_for=self, modal=True)
        dialog.set_default_size(450, -1)
        box = dialog.get_content_area()
        box.set_border_width(14)
        box.set_spacing(10)

        intro = Gtk.Label(xalign=0)
        intro.set_line_wrap(True)
        intro.set_markup(
            "<b>¿Por qué hace falta?</b>\n"
            "Valve bloquea las descargas anónimas (<i>Access Denied</i>) para Wallpaper Engine. "
            "Si inicias sesión <b>una sola vez</b> en el <tt>steamcmd</tt> oficial con tu cuenta "
            "de Steam, Valve guarda tu token oficial y podrás descargar fondos en 1 clic desde aquí.\n\n"
            "Esta app <b>nunca pide ni guarda tu contraseña</b>: el inicio de sesión se hace "
            "directamente en una ventana de terminal con <tt>steamcmd</tt>."
        )
        box.pack_start(intro, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.pack_start(Gtk.Label(label="Usuario de Steam:", xalign=0), False, False, 0)
        entry = Gtk.Entry()
        entry.set_placeholder_text("tu_usuario_de_steam")
        entry.set_text(get_steam_username())
        row.pack_start(entry, True, True, 0)
        box.pack_start(row, False, False, 0)

        note = Gtk.Label(xalign=0)
        note.set_line_wrap(True)
        note.get_style_context().add_class("dim-label")
        box.pack_start(note, False, False, 0)

        def on_launch_login(*_args):
            user = entry.get_text().strip()
            if not user:
                note.set_text("Escribe tu nombre de usuario de Steam primero.")
                return
            set_steam_username(user)
            self._update_account_btn_label()
            ok, msg = launch_steamcmd_login_terminal(user)
            note.set_text(msg)
            if ok:
                self.toast_overlay.show_toast("Completa el login en el terminal y ya podrás descargar", "avatar-default-symbolic")

        login_btn = icon_button("Iniciar sesión en terminal (steamcmd)", "utilities-terminal-symbolic")
        login_btn.get_style_context().add_class("suggested-action")
        login_btn.connect("clicked", on_launch_login)
        box.pack_start(login_btn, False, False, 0)

        dialog.add_button("Quitar cuenta", Gtk.ResponseType.REJECT)
        dialog.add_button("Guardar usuario", Gtk.ResponseType.OK)
        dialog.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        dialog.show_all()
        resp = dialog.run()
        entered = entry.get_text().strip()
        dialog.destroy()

        if resp == Gtk.ResponseType.REJECT:
            set_steam_username("")
            self._update_account_btn_label()
            self.toast_overlay.show_toast("Cuenta de steamcmd desconectada", "dialog-information-symbolic")
        elif resp == Gtk.ResponseType.OK:
            set_steam_username(entered)
            self._update_account_btn_label()
            if entered:
                self.toast_overlay.show_toast(f"Usuario guardado: {entered}", "emblem-ok-symbolic")
                if pending_wid:
                    self.start_download(pending_wid, force_direct=True)

    def _on_detail_open_steam(self, button):
        if self._selected_wid:
            self._open_in_steam(self._selected_wid)

    def _open_in_steam(self, wid):
        open_in_steam(wid)
        title = self.title_by_id.get(wid, wid)
        self.status_label.set_text(
            f"Abierto '{title}' en Steam. Al suscribirte se detectará y añadirá automáticamente."
        )
        self.toast_overlay.show_toast(
            f"Suscríbelo en Steam: lo detectaremos automáticamente",
            "applications-internet",
            duration_ms=3400,
        )
        self._watch_steam_download(wid)

    def _watch_steam_download(self, wid, timeout_seconds=180):
        """Vigila si Steam Desktop termina de descargar el item tras suscribirse,
        y en cuanto aparece lo repara automáticamente y actualiza la biblioteca."""
        if wid in self._watch_timers or is_already_downloaded(wid):
            return
        card = self.cards.get(wid)
        if card:
            card.set_applying(True)
        remaining = [timeout_seconds // 2]

        def poll():
            if is_already_downloaded(wid):
                self._watch_timers.pop(wid, None)
                threading.Thread(target=self._finish_external_download, args=(wid,), daemon=True).start()
                return False
            remaining[0] -= 1
            if remaining[0] <= 0:
                self._watch_timers.pop(wid, None)
                c = self.cards.get(wid)
                if c:
                    c.set_applying(False)
                return False
            return True

        self._watch_timers[wid] = GLib.timeout_add_seconds(2, poll)

    def _finish_external_download(self, wid):
        repaired, repair_msg = attempt_repair(wid)
        GLib.idle_add(self._on_external_download_ready, wid, repaired, repair_msg)

    def _on_external_download_ready(self, wid, repaired, repair_msg):
        title = self.title_by_id.get(wid, wid)
        card = self.cards.get(wid)
        if card:
            card.set_applying(False)
            card.set_badge("Ya la tienes")
        if wid == self._selected_wid:
            self.detail_download_btn.set_sensitive(False)
        msg = f"Descargado desde Steam: {title}"
        if repaired:
            self.append_log(f"--- Reparación automática ({title}): {repair_msg} ---\n")
        self.status_label.set_text(msg)
        self.toast_overlay.show_toast(msg, "emblem-ok-symbolic", duration_ms=3500)
        if self.on_downloaded:
            self.on_downloaded()
        return False

    def _on_detail_download(self, button):
        if self._selected_wid:
            self.start_download(self._selected_wid)

    def start_download(self, wid, force_direct=False):
        title = self.title_by_id.get(wid, wid)
        if not force_direct and not get_steam_username():
            self._prompt_download_method(wid, title)
            return

        size_text = format_size(self.filesize_by_id.get(wid))
        self.status_label.set_text(f"Descargando {title} ({size_text})...")
        self.append_log(f"\n--- Descargando {title} [{wid}] - {size_text} ---\n")
        card = self.cards.get(wid)
        if card:
            card.set_applying(True)
        threading.Thread(target=self._download_thread, args=(wid,), daemon=True).start()

    def _prompt_download_method(self, wid, title):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.INFO,
            text=f"Cómo descargar «{title}»",
        )
        dialog.format_secondary_text(
            "Valve bloquea las descargas anónimas del Workshop de Wallpaper Engine.\n\n"
            "• Abrir en Steam (recomendado ahora): abre el fondo en tu cliente Steam y, en cuanto "
            "pulses «Suscribirse», Elegir Fondo lo detecta, lo repara si hace falta y lo añade solo.\n"
            "• Configurar cuenta Steam: inicia sesión 1 vez en steamcmd para descargar en 1 clic sin salir de aquí."
        )
        RESP_STEAM = 1
        RESP_CONFIG = 2
        dialog.add_button("Cancelar", Gtk.ResponseType.CANCEL)
        dialog.add_button("Configurar cuenta Steam…", RESP_CONFIG)
        steam_btn = dialog.add_button("Abrir en Steam (auto-detectar)", RESP_STEAM)
        steam_btn.get_style_context().add_class("suggested-action")
        resp = dialog.run()
        dialog.destroy()
        if resp == RESP_STEAM:
            self._open_in_steam(wid)
        elif resp == RESP_CONFIG:
            self._open_steam_account_dialog(pending_wid=wid)

    def _download_thread(self, wid):
        ok, code, err_msg = download_workshop_item_detailed(
            wid, lambda line: GLib.idle_add(self.append_log, line)
        )

        # Reparacion automatica: si el wallpaper recien descargado tiene alguna de las
        # incompatibilidades conocidas del formato .pkg (ver wpelib/repair.py), se corrige
        # aqui mismo antes de que el usuario llegue a probarlo.
        repaired, repair_msg = False, None
        if ok:
            repaired, repair_msg = attempt_repair(wid)
            if repaired:
                GLib.idle_add(self.append_log, f"--- Reparacion automatica: {repair_msg} ---\n")

        GLib.idle_add(self._download_done, wid, ok, code, err_msg, repaired, repair_msg)

    def _download_done(self, wid, steamcmd_ok, code="ok", err_msg="", repaired=False, repair_msg=None):
        title = self.title_by_id.get(wid, wid)
        card = self.cards.get(wid)
        if card:
            card.set_applying(False)
        verified, detail = verify_workshop_download(wid) if steamcmd_ok else (False, None)

        if verified:
            self.status_label.set_markup(f"<span foreground='#2ecc71'>Descarga confirmada: {GLib.markup_escape_text(title)}</span>")
            self.append_log(f"--- Verificado en disco: {title} listo para usar ---\n")
            if card:
                card.set_badge("Ya la tienes")
            if wid == self._selected_wid:
                self.detail_download_btn.set_sensitive(False)
            self.toast_overlay.show_toast(f"Descargado y listo: {title}", "emblem-ok-symbolic", duration_ms=3500)
            extra = f"\n\nSe detectó y corrigió automáticamente una incompatibilidad conocida: {repair_msg}" if repaired else ""
            self.show_result_dialog(
                Gtk.MessageType.INFO, "Descarga completada",
                f"'{title}' se descargó correctamente y ya está disponible en la biblioteca.{extra}",
            )
            if self.on_downloaded:
                self.on_downloaded()
        else:
            reason = (err_msg or "steamcmd no confirmó la descarga (revisa el registro)") if not steamcmd_ok else detail
            self.status_label.set_markup(f"<span foreground='#e74c3c'>Falló la descarga: {GLib.markup_escape_text(title)}</span>")
            self.append_log(f"--- Descarga fallida o no verificada: {reason} ---\n")
            self.show_failed_download_dialog(wid, title, reason, code=code)
        return False

    def show_result_dialog(self, message_type, title, text):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=message_type,
            buttons=Gtk.ButtonsType.OK, text=title,
        )
        dialog.format_secondary_text(text)
        dialog.run()
        dialog.destroy()

    def show_failed_download_dialog(self, wid, title, reason, code="failed"):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.ERROR,
            text="No se pudo completar la descarga directa",
        )
        dialog.format_secondary_text(
            f"«{title}» no quedó instalado tras la descarga.\n\nMotivo: {reason}\n\n"
            "Puedes renovar tu sesión de steamcmd o abrirlo en Steam (al suscribirte lo detectaremos automáticamente)."
        )
        RESP_RELOGIN = 10
        dialog.add_button("Cerrar", Gtk.ResponseType.CLOSE)
        if code in ("login_required", "anonymous_blocked"):
            dialog.add_button("Configurar / renovar cuenta…", RESP_RELOGIN)
        steam_btn = dialog.add_button("Abrir en Steam (auto-detectar)", Gtk.ResponseType.APPLY)
        steam_btn.get_style_context().add_class("suggested-action")
        response = dialog.run()
        dialog.destroy()
        if response == Gtk.ResponseType.APPLY:
            self._open_in_steam(wid)
        elif response == RESP_RELOGIN:
            self._open_steam_account_dialog(pending_wid=wid)
