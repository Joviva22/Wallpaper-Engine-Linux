"""Tests unitarios de las mejoras estéticas de la interfaz (temas dinámicos,
extracción de color dominante, Cairo RoundedImage, tarjetas, toasts y PickerWindow)."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("HOME", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cairo  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import GdkPixbuf, Gtk  # noqa: E402

HAS_DISPLAY = Gtk.init_check()[0] if isinstance(Gtk.init_check(), tuple) else bool(Gtk.init_check())

from wpelib import ui  # noqa: E402

if HAS_DISPLAY:
    from wpelib import main_window, playlist_window, workshop_window  # noqa: E402


class ThemeAndColorTests(unittest.TestCase):
    def test_all_theme_presets_generate_valid_gtk_css(self):
        for name in ui.THEME_PRESETS:
            for density in ("rounded", "compact"):
                css = ui.build_css(name, style_density=density)
                self.assertIn("@define-color wpe_bg", css)
                self.assertIn("headerbar.wpe-headerbar", css)
                self.assertIn(".wpe-toast", css)
                self.assertIn(".wpe-selection-bar", css)
                if HAS_DISPLAY:
                    provider = Gtk.CssProvider()
                    errors = []
                    provider.connect("parsing-error", lambda _p, _s, err: errors.append(str(err)))
                    provider.load_from_data(css.encode("utf-8"))
                    self.assertEqual(errors, [], f"CSS parsing errors in {name}/{density}: {errors}")

    def test_custom_accent_override_in_css(self):
        css = ui.build_css("obsidian", accent_hex="#22aa88")
        self.assertIn("@define-color wpe_accent #22aa88;", css)

    def test_extract_dominant_color_from_pixbuf(self):
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 32)
        pb.fill(0x2060e0ff)  # azul vibrante
        color = ui.extract_dominant_color(pb, is_light_theme=False)
        self.assertIsNotNone(color)
        self.assertTrue(color.startswith("#") and len(color) == 7)
        r = int(color[1:3], 16)
        b = int(color[5:7], 16)
        self.assertGreater(b, r)

        light_color = ui.extract_dominant_color(pb, is_light_theme=True)
        self.assertIsNotNone(light_color)
        self.assertTrue(light_color.startswith("#") and len(light_color) == 7)

    def test_extract_dominant_color_handles_none_and_missing_path(self):
        self.assertIsNone(ui.extract_dominant_color(None))
        self.assertIsNone(ui.extract_dominant_color("/nonexistent/image.png"))

    def test_classify_dominant_color_buckets(self):
        cases = [
            (0x2060e8ff, "blue"),
            (0x9b4de8ff, "purple"),
            (0xe83050ff, "red"),
            (0xf0a820ff, "warm"),
            (0x28b858ff, "green"),
            (0x12141aff, "dark"),
            (0xeceef2ff, "light"),
        ]
        for rgba, expected in cases:
            pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 24, 24)
            pb.fill(rgba)
            self.assertEqual(ui.classify_dominant_color(pb), expected, hex(rgba))


@unittest.skipUnless(HAS_DISPLAY, "sin pantalla")
class WidgetsAestheticTests(unittest.TestCase):
    def test_rounded_image_draws_to_cairo_surface(self):
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 36)
        pb.fill(0x7c6cf0ff)
        img = ui.RoundedImage(pb, width=120, height=68, radius=10)
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 120, 68)
        cr = cairo.Context(surface)
        alloc = img.get_allocation()
        alloc.width = 120
        alloc.height = 68
        img.size_allocate(alloc)
        img.set_vignette(True)
        img._on_draw(img, cr)
        img.set_from_pixbuf(None)
        img._on_draw(img, cr)
        img.destroy()

    def test_wallpaper_card_clean_idle_overlays_and_zoom(self):
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 36)
        pb.fill(0x334455ff)
        card = ui.WallpaperCard(
            "123", "Test Fondo", "Anime", pb,
            favorite=False, badge="Funciona", assigned=False, kind="Scene",
            card_size=ui.CARD_SIZES["M"], assigned_label="En DP-1",
        )
        # En reposo: menu y corazon no-favorito ocultos; tipo visible
        self.assertFalse(card.menu_btn.get_visible())
        self.assertFalse(card.heart_btn.get_visible())
        self.assertTrue(card.type_label.get_visible())
        self.assertFalse(card.assigned_pill.get_visible())

        # Marcar favorito mantiene visible la estrella en reposo
        card.set_favorite(True)
        self.assertTrue(card.heart_btn.get_visible())

        # Asignar reemplaza la píldora de tipo por la píldora de pantalla activa
        card.set_assigned(True, label="En HDMI-A-1")
        self.assertTrue(card.assigned_pill.get_visible())
        self.assertEqual(card.assigned_pill.get_text(), "En HDMI-A-1")
        self.assertFalse(card.type_label.get_visible())

        # Cambio de tamaño S/M/L
        card.set_card_size(*ui.CARD_SIZES["L"])
        self.assertEqual(card.image.get_size_request(), ui.CARD_SIZES["L"])

        # Modo escaparate oculta título/subtítulo debajo de la imagen
        card.set_showcase_mode(True)
        self.assertFalse(card.title_label.get_visible())
        self.assertFalse(card.subtitle_label.get_visible())
        card.set_showcase_mode(False)
        self.assertTrue(card.title_label.get_visible())

        # Estado "Aplicando..." sustituye la píldora de asignado
        card.set_applying(True)
        self.assertTrue(card.applying_pill.get_visible())
        self.assertFalse(card.assigned_pill.get_visible())
        card.set_applying(False)
        self.assertFalse(card.applying_pill.get_visible())
        self.assertTrue(card.assigned_pill.get_visible())
        card.destroy()

    def test_toast_overlay_shows_and_cleans_up(self):
        child = Gtk.Box()
        overlay = ui.ToastOverlay(child)
        overlay.show_toast("Fondo aplicado", "emblem-ok-symbolic", duration_ms=5000)
        self.assertTrue(overlay.revealer.get_reveal_child())
        self.assertEqual(overlay._label.get_text(), "Fondo aplicado")
        overlay.destroy()
        self.assertIsNone(overlay._timeout_id)

    def test_picker_window_aesthetic_features(self):
        win = main_window.PickerWindow()
        try:
            self.assertIsInstance(win.get_titlebar(), Gtk.HeaderBar)
            self.assertEqual(set(win.zoom_buttons.keys()), {"S", "M", "L"})

            # Monitor radios en sidebar tienen miniatura redondeada
            for radio in win.sidebar_monitor_radios.values():
                self.assertIsInstance(radio.thumb_image, ui.RoundedImage)

            # Inyectar un item de prueba para comprobar contadores, filtros y detalle
            pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 36)
            pb.fill(0x5090d0ff)
            win.all_items = [{
                "id": "999",
                "title": "Paisaje Estrellado",
                "type": "Scene",
                "rating": "Everyone",
                "tags": ["Anime", "Space"],
                "thumb": None,
                "preview_path": None,
                "pixbuf": pb,
                "mtime": 0,
            }]
            win.items_by_id = {"999": win.all_items[0]}
            win.filters_btn.set_tag_options(["Anime", "Space"])
            win.grid_stack.show_all()
            win.rebuild_cards()
            win._update_sidebar_counts()
            win._refresh_filter_state()

            self.assertEqual(win.tab_buttons["Todos"].count_label.get_text(), "1")
            self.assertEqual(win.grid_stack.get_visible_child_name(), "grid")

            # Búsqueda sin resultados -> estado vacío + chip de filtro activo
            win.search_entry.set_text("inexistente_xyz")
            win.on_filters_changed()
            self.assertEqual(win.grid_stack.get_visible_child_name(), "empty")
            self.assertTrue(win.active_filters_box.get_visible())

            # Limpiar filtros restaura la cuadrícula
            win._clear_all_filters()
            self.assertEqual(win.grid_stack.get_visible_child_name(), "grid")
            self.assertFalse(win.active_filters_box.get_visible())

            # Panel de detalle: barra de acento + etiquetas clicables
            win._update_detail_panel("999")
            tag_children = win.detail_tags_box.get_children()
            self.assertEqual(len(tag_children), 2)
            self.assertIsInstance(tag_children[0].get_child(), Gtk.Button)

            # Cambio de tema en vivo + zoom + modo escaparate + filtro color + aleatorio
            win._set_theme("catppuccin", accent_mode="auto", notify=False)
            self.assertEqual(win.theme_name, "catppuccin")
            self.assertEqual(win.accent_mode, "auto")
            win.zoom_buttons["L"].set_active(True)
            self.assertEqual(win.card_size_key, "L")

            win.showcase_btn.set_active(True)
            self.assertTrue(win.showcase_mode)
            self.assertFalse(win.cards["999"].title_label.get_visible())

            # Filtro por color dominante (item 999 es azul 0x5090d0)
            win.color_buttons["red"].set_active(True)
            self.assertEqual(win.grid_stack.get_visible_child_name(), "empty")
            win.color_buttons["blue"].set_active(True)
            self.assertEqual(win.grid_stack.get_visible_child_name(), "grid")
            win._clear_all_filters()
            self.assertIsNone(win.selected_color)

            # Indicador "Aplicando..." en tarjeta + Sorpréndeme respetando filtros
            win._set_applying(win.target_monitor, "999")
            self.assertTrue(win.cards["999"].applying_pill.get_visible())
            win._set_applying(win.target_monitor, None)
            self.assertFalse(win.cards["999"].applying_pill.get_visible())

            applied = []
            win.assign_and_apply = lambda wid, monitor=None: applied.append(wid)
            win.on_random_clicked()
            self.assertEqual(applied, ["999"])

            # Widget Ahora en pantalla + acento libre + estilo compacto
            self.assertIsInstance(win.now_playing_image, ui.RoundedImage)
            win._set_theme("nord", accent_mode="custom", custom_accent="#ff5588", style_density="compact", notify=False)
            self.assertEqual(win.accent_mode, "custom")
            self.assertEqual(win.custom_accent, "#ff5588")
            self.assertEqual(win.style_density, "compact")

            # Barra flotante de selección múltiple (con >=2 elementos)
            pb2 = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 36)
            pb2.fill(0xe83050ff)
            win.all_items.append({
                "id": "1000", "title": "Segundo Fondo", "type": "Video", "rating": "Everyone",
                "tags": ["Anime"], "thumb": None, "preview_path": None, "pixbuf": pb2, "mtime": 0,
            })
            win.items_by_id["1000"] = win.all_items[-1]
            win.rebuild_cards()
            win.flowbox.select_all()
            self.assertTrue(win.selection_bar_revealer.get_reveal_child())
            self.assertIn("2", win.selection_count_label.get_text())
            win.flowbox.unselect_all()
            self.assertFalse(win.selection_bar_revealer.get_reveal_child())
        finally:
            win.destroy()

    def test_secondary_windows_unified_design(self):
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 36)
        pb.fill(0x3366ccff)
        ws = workshop_window.WorkshopBrowserWindow(on_downloaded=lambda: None)
        try:
            self.assertIsInstance(ws.get_titlebar(), Gtk.HeaderBar)
            self.assertIsInstance(ws.detail_image, ui.RoundedImage)
            self.assertFalse(ws.log_expander.get_expanded())
            ws.append_log("Descargando...\n")
            self.assertTrue(ws.log_expander.get_expanded())
        finally:
            ws.destroy()

        pl = playlist_window.PlaylistWindow(
            ["HDMI-A-1"],
            [{"id": "1", "title": "Fondo A", "pixbuf": pb}],
        )
        try:
            self.assertIsInstance(pl.get_titlebar(), Gtk.HeaderBar)
            self.assertIsInstance(pl.enabled_check, Gtk.Switch)
            self.assertEqual(len(pl.avail_store), 1)
            self.assertIsInstance(pl.avail_store[0][2], GdkPixbuf.Pixbuf)
        finally:
            pl.destroy()


if __name__ == "__main__":
    unittest.main()
