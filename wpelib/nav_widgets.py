"""Widgets de navegación y filtros de la ventana principal: botón de filtros
(con scroll de etiquetas y helpers para chips removibles) y botones de la barra
lateral (con contadores opcionales y miniaturas redondeadas de monitor)."""
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Pango

from .ui import RoundedImage


class FiltersMenuButton(Gtk.MenuButton):
    """Boton unico 'Filtros' con un popover que agrupa etiquetas (deben estar
    todas presentes), clasificacion (basta con una) y tipo en checkboxes."""

    def __init__(self, tag_options, rating_options, on_change=None, initial_ratings=None,
                 type_options=(), initial_types=None):
        super().__init__()
        self.on_change = on_change
        self.tag_checks = {}
        self.rating_checks = {}
        self.type_checks = {}
        self._suppress = False

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(12)

        tags_hdr = Gtk.Label(label="ETIQUETAS", xalign=0)
        tags_hdr.get_style_context().add_class("wpe-detail-section-title")
        box.pack_start(tags_hdr, False, False, 0)

        self.tag_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tag_scroll = Gtk.ScrolledWindow()
        tag_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        tag_scroll.set_propagate_natural_height(True)
        tag_scroll.set_max_content_height(190)
        tag_scroll.get_style_context().add_class("wpe-borderless-scroll")
        tag_scroll.add(self.tag_box)
        box.pack_start(tag_scroll, False, False, 0)

        box.pack_start(Gtk.Separator(), False, False, 4)

        rat_hdr = Gtk.Label(label="CLASIFICACION", xalign=0)
        rat_hdr.get_style_context().add_class("wpe-detail-section-title")
        box.pack_start(rat_hdr, False, False, 0)
        for opt in rating_options:
            cb = Gtk.CheckButton(label=opt)
            cb.set_active(initial_ratings is not None and opt in initial_ratings)
            cb.connect("toggled", self._on_toggled)
            box.pack_start(cb, False, False, 0)
            self.rating_checks[opt] = cb

        box.pack_start(Gtk.Separator(), False, False, 4)
        type_hdr = Gtk.Label(label="TIPO", xalign=0)
        type_hdr.get_style_context().add_class("wpe-detail-section-title")
        box.pack_start(type_hdr, False, False, 0)
        for opt in type_options:
            cb = Gtk.CheckButton(label=opt)
            cb.set_active(initial_types is not None and opt in initial_types)
            cb.connect("toggled", self._on_toggled)
            box.pack_start(cb, False, False, 0)
            self.type_checks[opt] = cb

        popover = Gtk.Popover()
        popover.add(box)
        self.set_popover(popover)

        self.set_tag_options(tag_options)
        box.show_all()

    def set_tag_options(self, options, checked=None):
        preserve = set(checked) if checked is not None else set(self.get_selected_tags())
        for child in list(self.tag_box.get_children()):
            self.tag_box.remove(child)
        self.tag_checks = {}
        for opt in options:
            cb = Gtk.CheckButton(label=opt)
            cb.set_active(opt in preserve)
            cb.connect("toggled", self._on_toggled)
            self.tag_box.pack_start(cb, False, False, 0)
            self.tag_checks[opt] = cb
        self.tag_box.show_all()
        self._update_label()

    def _on_toggled(self, cb):
        if self._suppress:
            return
        self._update_label()
        if self.on_change:
            self.on_change()

    def set_tag_active(self, tag, active):
        cb = self.tag_checks.get(tag)
        if cb is not None and cb.get_active() != bool(active):
            cb.set_active(bool(active))

    def set_rating_active(self, rating, active):
        cb = self.rating_checks.get(rating)
        if cb is not None and cb.get_active() != bool(active):
            cb.set_active(bool(active))

    def set_type_active(self, kind, active):
        cb = self.type_checks.get(kind)
        if cb is not None and cb.get_active() != bool(active):
            cb.set_active(bool(active))

    def clear_all(self, default_ratings=("Everyone",)):
        self._suppress = True
        try:
            for cb in self.tag_checks.values():
                cb.set_active(False)
            for opt, cb in self.rating_checks.items():
                cb.set_active(opt in default_ratings)
            for cb in self.type_checks.values():
                cb.set_active(False)
        finally:
            self._suppress = False
        self._update_label()
        if self.on_change:
            self.on_change()

    def get_selected_tags(self):
        return [opt for opt, cb in self.tag_checks.items() if cb.get_active()]

    def get_selected_ratings(self):
        return [opt for opt, cb in self.rating_checks.items() if cb.get_active()]

    def get_selected_types(self):
        return [opt for opt, cb in self.type_checks.items() if cb.get_active()]

    def _update_label(self):
        count = (len(self.get_selected_tags()) + len(self.get_selected_ratings())
                 + len(self.get_selected_types()))
        self.set_label(f"Filtros ({count})" if count else "Filtros")


def _nav_content(icon_name, title, subtitle=None, show_count=False, thumb_pixbuf=None, use_thumb=False):
    content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    thumb_widget = None
    if use_thumb:
        thumb_widget = RoundedImage(thumb_pixbuf, width=44, height=25, radius=5)
        thumb_widget.set_valign(Gtk.Align.CENTER)
        content.pack_start(thumb_widget, False, False, 0)
    else:
        content.pack_start(Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON), False, False, 0)

    subtitle_label = None
    if subtitle is not None:
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        vbox.pack_start(Gtk.Label(label=title, xalign=0), False, False, 0)
        subtitle_label = Gtk.Label(label=subtitle, xalign=0)
        subtitle_label.set_ellipsize(Pango.EllipsizeMode.END)
        subtitle_label.set_max_width_chars(16)
        subtitle_label.get_style_context().add_class("dim-label")
        vbox.pack_start(subtitle_label, False, False, 0)
        content.pack_start(vbox, True, True, 0)
    else:
        content.pack_start(Gtk.Label(label=title, xalign=0), True, True, 0)

    count_label = None
    if show_count:
        count_label = Gtk.Label(label="")
        count_label.get_style_context().add_class("wpe-nav-count")
        count_label.set_valign(Gtk.Align.CENTER)
        count_label.set_no_show_all(True)
        content.pack_end(count_label, False, False, 0)

    return content, subtitle_label, count_label, thumb_widget


def make_nav_radio(group, icon_name, title, subtitle=None, show_count=False, thumb_pixbuf=None, use_thumb=False):
    btn = Gtk.RadioButton.new_from_widget(group) if group else Gtk.RadioButton.new(None)
    btn.set_mode(False)
    btn.get_style_context().add_class("wpe-nav-item")
    content, subtitle_label, count_label, thumb_widget = _nav_content(
        icon_name, title, subtitle, show_count=show_count, thumb_pixbuf=thumb_pixbuf, use_thumb=use_thumb
    )
    btn.count_label = count_label
    btn.thumb_image = thumb_widget
    btn.add(content)
    return btn, subtitle_label


def make_nav_button(icon_name, title):
    btn = Gtk.Button()
    btn.set_relief(Gtk.ReliefStyle.NONE)
    btn.get_style_context().add_class("wpe-nav-item")
    content, _, _, _ = _nav_content(icon_name, title)
    btn.add(content)
    return btn
