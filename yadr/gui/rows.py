"""Content column widgets: thumbnails, item rows, collection rows, the movie block, the other section and the export
checkbox. Each row has .title, .hot_widget and refresh(); the window calls them."""
import functools

from gi.repository import Adw, Gdk, GLib, Gtk

CHANNELS = {1: "Mono", 2: "Stereo", 6: "5.1"}
INTERACTIVE = "Interactive. Play it, it can't be exported."
ACTION_LABELS = {"play": "Play", "export": "Export…", "details": "Details"}


def clock(s):
    h, rest = divmod(round(s), 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def long_time(s):
    h, m = divmod(round(s / 60), 60)
    return f"{h} h {m} min" if h else f"{m} min"


def thumb_size(item, width):
    return width, round(width * (9 / 16 if item["aspect"] == "16:9" else 3 / 4))


def audio_text(a):
    channels = CHANNELS.get(a["channels"], f"{a['channels']} channels")
    return ", ".join(x for x in (a["language"], a["codec"], channels, a.get("note")) if x)


def sub_text(s):
    return ", ".join(x for x in (s["language"], s.get("note")) if x)


def leaf_titles(item):
    """The titles a row stands for: a collection stands for its parts."""
    return [p["title"] for p in item["parts"]] if item["type"] == "collection" else [item["title"]]


@functools.cache
def texture(path):
    return Gdk.Texture.new_from_filename(path)


def sync_name(label, name):
    """Show the effective name, but never overwrite a name the user is typing."""
    if not label.get_editing() and label.get_text() != name:
        label.set_text(name)


def name_label(win, item, css):
    """Inline rename: click or F2 to edit, Enter saves, Esc cancels (Gtk.EditableLabel does the editing)."""
    lbl = Gtk.EditableLabel(css_classes=[css])
    lbl.item = item  # MovieBlock points this at the version on screen
    lbl.set_text(win.name_of(item))
    lbl.connect("notify::editing", _editing_changed, win)
    keys = Gtk.ShortcutController()
    keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("F2"),
                                       Gtk.CallbackAction.new(lambda *_: lbl.set_editing(True) or True)))
    lbl.add_controller(keys)
    return lbl


def _editing_changed(lbl, _pspec, win):
    if lbl.get_editing():
        return
    name = lbl.get_text().strip()
    if name != win.name_of(lbl.item):
        win.rename(lbl.item["title"], name)


def track_hover(win, widget, title):
    """Hovering or focusing a row lights its rings on the map."""
    motion = Gtk.EventControllerMotion()
    motion.connect("enter", lambda *_: win.discmap.set_row(title))
    motion.connect("leave", lambda *_: win.discmap.set_row(None))
    widget.add_controller(motion)
    focus = Gtk.EventControllerFocus()
    focus.connect("enter", lambda *_: win.discmap.set_row(title))
    focus.connect("leave", lambda *_: win.discmap.set_row(None))
    widget.add_controller(focus)


class Pick(Gtk.CheckButton):
    """A row's export checkbox. Rows set it from the selection; only a click calls on_click."""

    def __init__(self, on_click):
        super().__init__(css_classes=["pick"], valign=Gtk.Align.CENTER, tooltip_text="Select for export")
        self.on_click, self.quiet = on_click, False
        self.connect("toggled", self._toggled)

    def set_state(self, on, partial=False):
        self.quiet = True  # a programmatic change must not look like a click (it would undo the selection)
        self.set_active(on)
        self.set_inconsistent(partial)
        self.quiet = False

    def _toggled(self, _b):
        if not self.quiet:
            self.on_click(self.get_active())


class Thumb(Gtk.Overlay):
    """A pressed-tone box with the title number until the jpg arrives, then the picture fades in."""

    def __init__(self, title, size):
        super().__init__()
        self.shown = False
        self.add_css_class("thumb")
        self.set_size_request(*size)
        num = Gtk.Label(label=str(title), css_classes=["thumb-number"])
        self.set_child(num)

    def show(self, path):
        if self.shown or not path:
            return
        try:
            pic = Gtk.Picture.new_for_paintable(texture(path))
        except GLib.Error:  # unreadable jpg: keep the placeholder
            return
        pic.set_content_fit(Gtk.ContentFit.COVER)
        fade = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE, transition_duration=150)
        fade.set_child(pic)
        self.add_overlay(fade)
        self.shown = True
        GLib.idle_add(fade.set_reveal_child, True)  # reveal on the next idle so the fade runs


def action_button(win, kind, item):
    btn = Gtk.Button(label=ACTION_LABELS[kind], css_classes=["flat"])
    if kind == "play":
        btn.connect("clicked", lambda b: win.play(item, button=b))
    elif kind == "export":
        btn.connect("clicked", lambda _b: win.open_export(item))
    else:
        btn.connect("clicked", lambda b: win.open_details(item, b))  # the panel gives focus back to this button
    return btn


def open_on_click(row, widget, open_fn):
    """Clicking the widget, or pressing Enter on the row, calls open_fn (which opens the detail panel)."""
    click = Gtk.GestureClick()
    click.connect("pressed", lambda *_: open_fn())
    widget.add_controller(click)
    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", lambda _c, key, *_: key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
                 and (open_fn() or True))
    row.add_controller(keys)


class ItemRow(Gtk.Box):
    """One title: export checkbox, thumb, name, duration, and its actions. Used for extras, collection parts, the
    flat list and the other section."""

    def __init__(self, win, item, actions=("play", "export", "details"), placeholder=False):
        super().__init__(spacing=16)
        self.add_css_class("item-row")
        self.add_css_class("pick-row")
        self.win, self.title, self.item, self.hot_widget = win, item["title"], item, self
        self.pick = Pick(lambda on: win.select([self.title], on)) if item["exportable"] else None
        if self.pick:
            self.append(self.pick)
        self.thumb = Thumb(item["title"], thumb_size(item, 112)) if placeholder else win.thumb(item, 112)
        self.append(self.thumb)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        self.name = name_label(win, item, "item-name")
        self.meta = Gtk.Label(xalign=0, css_classes=["secondary", "tnum"])
        self.meta.set_text(INTERACTIVE if item["interactive"] else clock(item["duration"]))
        col.append(self.name)
        col.append(self.meta)
        self.append(col)
        buttons = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        self.actions = [action_button(win, kind, item) for kind in actions]
        for b in self.actions:
            buttons.append(b)
        self.append(buttons)
        if "details" in actions:
            self.details = self.actions[list(actions).index("details")]
            self.set_focusable(True)
            open_on_click(self, self.thumb, lambda: win.open_details(item, self.details))
        track_hover(win, self, self.title)
        win.rows.append(self)
        self.refresh()

    def refresh(self):
        name = self.win.name_of(self.item)
        sync_name(self.name, name)
        for b in self.actions:  # "Play" alone means nothing to a screen reader
            b.update_property([Gtk.AccessibleProperty.LABEL], [f"{b.get_label()} {name}"])
        if self.pick:
            self.pick.set_state(self.title in self.win.selected)
            self.pick.update_property([Gtk.AccessibleProperty.LABEL], [f"Select {name}"])


class CollectionRow(Gtk.Box):
    """A play-all collection: a disclosure row whose parts slide down under it. Its checkbox selects the parts."""

    def __init__(self, win, item, expanded):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win, self.title, self.item = win, item["title"], item
        self.parts = leaf_titles(item)
        head = Gtk.Box(spacing=16)
        head.add_css_class("item-row")
        head.add_css_class("pick-row")
        self.hot_widget = head
        self.pick = Pick(self._picked) if item["exportable"] else None
        self.chevron = Gtk.Button(icon_name="pan-end-symbolic", css_classes=["flat", "chevron"])
        self.chevron.connect("clicked", lambda _b: self._set_open(not self.reveal.get_reveal_child()))
        self.name = name_label(win, item, "item-name")
        meta = Gtk.Label(xalign=0, hexpand=True, css_classes=["secondary", "tnum"])
        meta.set_text(f"{len(item['parts'])} parts, {clock(item['duration'])}")
        play = Gtk.Button(label=ACTION_LABELS["play"], css_classes=["flat"])
        play.connect("clicked", lambda b: win.play(item, button=b))
        export = Gtk.Button(label=ACTION_LABELS["export"], css_classes=["flat"])
        export.connect("clicked", lambda _b: win.open_export(item))
        for w in (self.pick, self.chevron, self.name, meta, play, export):
            if w:
                head.append(w)
        self.reveal = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, transition_duration=220)
        parts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        parts.set_margin_start(40)
        for p in item["parts"]:
            parts.append(ItemRow(win, p))
        self.reveal.set_child(parts)
        self.append(head)
        self.append(self.reveal)
        self._set_open(expanded)
        track_hover(win, head, self.title)
        win.rows.append(self)

    def _set_open(self, on):
        self.reveal.set_reveal_child(on)
        label = "Hide parts" if on else "Show parts"
        self.chevron.set_tooltip_text(label)
        self.chevron.update_property([Gtk.AccessibleProperty.LABEL], [label])
        (self.chevron.add_css_class if on else self.chevron.remove_css_class)("open")

    def _picked(self, on):
        self.win.select(self.parts, on)
        if not on:  # unticking also drops the collection's own title, which the flat list may have picked
            self.win.select([self.title], False)

    def refresh(self):
        sync_name(self.name, self.win.name_of(self.item))
        if self.pick:
            chosen = sum(t in self.win.selected for t in self.parts)
            on = self.title in self.win.selected or chosen == len(self.parts)
            self.pick.set_state(on, not on and chosen > 0)


class OtherSection(Gtk.Box):
    """Menus, games and galleries: collapsed, Play only, no thumbnails."""

    def __init__(self, win, items):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        content = Adw.ButtonContent(label=f"Menus, games and galleries ({len(items)})",
                                    icon_name="pan-end-symbolic", halign=Gtk.Align.START)
        self.head = Gtk.Button(child=content, css_classes=["flat", "section-toggle", "chevron"])
        self.head.connect("clicked", lambda _b: self._set_open(not self.reveal.get_reveal_child()))
        self.reveal = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, transition_duration=220)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for it in items:
            rows.append(ItemRow(win, it, actions=("play",), placeholder=True))
        self.reveal.set_child(rows)
        self.append(self.head)
        self.append(self.reveal)

    def _set_open(self, on):
        self.reveal.set_reveal_child(on)
        (self.head.add_css_class if on else self.head.remove_css_class)("open")


def _labeled(text, widget):
    box = Gtk.Box(spacing=12)
    box.append(Gtk.Label(label=text, xalign=0, width_request=80, css_classes=["secondary"]))
    box.append(widget)
    return box


class MovieBlock(Gtk.Box):
    """The movie: the selected version's thumb, name and meta, its track pickers, Play and Export. Its checkbox
    and thumb act on the version on screen."""

    def __init__(self, win, movie):
        super().__init__(spacing=24)
        self.add_css_class("pick-row")
        self.win, self.hot_widget = win, self
        self.versions = [movie["main"], *movie["versions"]]
        self.pick = Pick(lambda on: win.select([self.title], on))
        self.append(self.pick)
        self.thumb_slot = Adw.Bin(valign=Gtk.Align.START)
        self.append(self.thumb_slot)
        open_on_click(self, self.thumb_slot, lambda: win.open_details(self.item, self.play_btn))
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True, valign=Gtk.Align.START)
        self.name = name_label(win, movie["main"], "movie-name")
        self.meta = Gtk.Label(xalign=0, wrap=True, css_classes=["secondary", "tnum"])
        col.append(self.name)
        col.append(self.meta)
        if len(self.versions) > 1:
            seg = Gtk.Box(css_classes=["linked"])
            group = None
            for v in self.versions:
                btn = Gtk.ToggleButton(label=v.get("versionLabel") or long_time(v["duration"]))
                btn.set_group(group)
                if group is None:
                    btn.set_active(True)
                group = group or btn
                btn.connect("toggled", lambda b, v=v: b.get_active() and self.show(v))
                seg.append(btn)
            col.append(seg)
        self.audio, self.subs = Gtk.DropDown(), Gtk.DropDown()
        col.append(_labeled("Audio", self.audio))
        col.append(_labeled("Subtitles", self.subs))
        buttons = Gtk.Box(spacing=8, margin_top=8)
        self.play_btn = Gtk.Button(label="Play", css_classes=["laser-fill"])
        self.play_btn.connect("clicked", lambda b: win.play(self.item, *self.picks(), button=b))
        export = Gtk.Button(label=ACTION_LABELS["export"])
        export.connect("clicked", lambda _b: win.open_export(self.item))
        buttons.append(self.play_btn)
        buttons.append(export)
        col.append(buttons)
        self.append(col)
        self.thumbs = {v["title"]: win.thumb(v, 240) for v in self.versions}  # one per version, reused
        self.show(self.versions[0])
        win.rows.append(self)

    def show(self, item):
        self.item, self.title = item, item["title"]
        self.thumb_slot.set_child(self.thumbs[item["title"]])
        self.name.item = item
        self.refresh()
        n = item["chapters"]
        self.meta.set_text(f"{long_time(item['duration'])}, {n} chapter{'' if n == 1 else 's'}, "
                           f"{item['sizeBytes'] / 1e9:.1f} GB")
        self.audio_ids = [a["id"] for a in item["audio"]]
        self.audio.set_model(Gtk.StringList.new([audio_text(a) for a in item["audio"]] or ["No audio"]))
        self.audio.set_sensitive(bool(self.audio_ids))
        self.sub_ids = [None] + [s["id"] for s in item["subs"]]
        self.subs.set_model(Gtk.StringList.new(["Off"] + [sub_text(s) for s in item["subs"]]))

    def picks(self):
        """The audio and subtitle ids chosen on screen (None for the default)."""
        audio = self.audio_ids[self.audio.get_selected()] if self.audio_ids else None
        return audio, self.sub_ids[self.subs.get_selected()]

    def refresh(self):
        sync_name(self.name, self.win.name_of(self.item))
        self.pick.set_state(self.title in self.win.selected)
