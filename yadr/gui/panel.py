"""The detail panel (spec 4.4): a 560 px sheet that slides in over the content column. Preview, name, Play and Export,
tracks, and the chapter list with range selection."""
from gi.repository import Gdk, Gtk

from ..app import chapter_span
from .rows import Thumb, audio_text, clock, name_label, sub_text, sync_name, thumb_size

WIDTH = 560
CHAPTER_THUMB = 96
MIN_CHAPTER_S = 2


def range_label(a, b):
    return f"Chapter {a}" if a == b else f"Chapters {a}–{b}"


def _in_button(widget, row):
    while widget and widget is not row:
        if isinstance(widget, Gtk.Button):
            return True
        widget = widget.get_parent()
    return False


class DetailPanel(Gtk.Revealer):
    def __init__(self, win):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT, transition_duration=220,
                         halign=Gtk.Align.END, vexpand=True)
        self.win, self.item, self.opener, self.range = win, None, None, None
        self.preview = self.name = self.play_btn = self.range_bar = self.range_lbl = None
        self.chapters = []  # (chapter number, row, thumb)
        close = Gtk.Button(icon_name="window-close-symbolic", css_classes=["flat"], halign=Gtk.Align.END,
                           tooltip_text="Close", margin_top=12, margin_end=12)
        close.update_property([Gtk.AccessibleProperty.LABEL], ["Close details"])
        close.connect("clicked", lambda _b: self.close())
        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["detail-panel"], width_request=WIDTH)
        frame.append(close)
        frame.append(self.scroller)
        self.set_child(frame)

    def is_open(self):
        return self.get_reveal_child()

    def open(self, item, opener):
        """Opens the panel on item. opener gets the focus back when the panel closes."""
        self.item, self.opener, self.range = item, opener, None
        self.scroller.set_child(self._content())
        self.set_reveal_child(True)
        self.win.discmap.pin(item["title"])
        if item["chapters"] > 1:  # the chapter thumbs are made in the background; the poll fills them in
            title = item["title"]
            self.win._background(lambda: self.win.app.chapter_thumbs(title))
        self.refresh()
        self.play_btn.grab_focus()

    def close(self):
        if not self.is_open():
            return
        self.set_reveal_child(False)
        self.win.discmap.pin(None)
        if self.opener and self.opener.get_mapped():
            self.opener.grab_focus()
        self.item = None

    def refresh(self):
        """Called on every poll and after renames: names, the preview and any chapter thumbs that became ready."""
        if not self.is_open():
            return
        title = self.item["title"]
        sync_name(self.name, self.win.name_of(self.item))
        self.win.load_thumb(self.preview, title)
        ready = set(self.win.chapter_ready.get(str(title), ()))
        for n, _row, thumb in self.chapters:
            if n in ready:
                thumb.show(self.win.app.thumb_path(self.win.disc["id"], title, n))

    def _content(self):
        it, win = self.item, self.win
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_bottom=24, margin_start=24,
                      margin_end=24)
        self.chapters = []
        self.preview = Thumb(it["title"], thumb_size(it, WIDTH - 48))
        box.append(self.preview)
        self.name = name_label(win, it, "movie-name")
        box.append(self.name)
        n = it["chapters"]
        size = f"{it['sizeBytes'] / 1e9:.1f} GB"
        meta = f"{clock(it['duration'])}, {n} chapter{'' if n == 1 else 's'}, {size}, {it['aspect']}, " \
               f"{win.disc['standard']}"
        box.append(Gtk.Label(label=meta, xalign=0, wrap=True, css_classes=["secondary", "tnum"]))
        buttons = Gtk.Box(spacing=8)
        audio, sub = win.track_picks(it["title"])
        self.play_btn = Gtk.Button(label="Play", css_classes=["laser-fill"])
        self.play_btn.connect("clicked", lambda b: win.play(it, audio, sub, b))
        export = Gtk.Button(label="Export…")
        export.connect("clicked", lambda _b: win.open_export(it))
        buttons.append(self.play_btn)
        buttons.append(export)
        box.append(buttons)
        box.append(self._heading("Tracks"))
        box.append(self._tracks(it))
        box.append(self._heading("Chapters"))
        box.append(self._chapters(it) if n > 1 else Gtk.Label(label="This title has one chapter.", xalign=0,
                                                                css_classes=["secondary"]))
        return box

    @staticmethod
    def _heading(text):
        return Gtk.Label(label=text, xalign=0, css_classes=["sub-heading"], margin_top=8)

    def _tracks(self, it):
        if it["interactive"]:
            return Gtk.Label(label="Interactive. This title can only be played.", xalign=0, wrap=True,
                             css_classes=["secondary"])
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for label, tracks, text, empty in (("Audio", it["audio"], audio_text, "No audio tracks."),
                                           ("Subtitles", it["subs"], sub_text, "No subtitles.")):
            box.append(Gtk.Label(label=label, xalign=0, css_classes=["secondary"]))
            for t in tracks:
                box.append(Gtk.Label(label=text(t), xalign=0, wrap=True))
            if not tracks:
                box.append(Gtk.Label(label=empty, xalign=0, css_classes=["secondary"]))
        return box

    def _chapters(self, it):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.range_bar = Gtk.Box(spacing=12, css_classes=["range-bar"], visible=False)
        self.range_lbl = Gtk.Label(xalign=0, hexpand=True, css_classes=["tnum"])
        export = Gtk.Button(label="Export chapters…", css_classes=["flat"])
        export.connect("clicked", lambda _b: self.win.open_export(it, self.range))
        clear = Gtk.Button(label="Clear", css_classes=["flat"])
        clear.connect("clicked", lambda _b: self._set_range(None))
        for w in (self.range_lbl, export, clear):
            self.range_bar.append(w)
        box.append(self.range_bar)
        for n in range(1, it["chapters"] + 1):
            span = chapter_span(it, n)
            if not span or span[1] - span[0] < MIN_CHAPTER_S:
                continue
            row, thumb = self._chapter_row(it, n, span)
            self.chapters.append((n, row, thumb))
            box.append(row)
        return box

    def _chapter_row(self, it, n, span):
        row = Gtk.Box(spacing=16, css_classes=["item-row", "chapter"], focusable=True)
        thumb = Thumb(n, thumb_size(it, CHAPTER_THUMB))
        row.append(thumb)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        col.append(Gtk.Label(label=f"Chapter {n}", xalign=0, css_classes=["item-name"]))
        col.append(Gtk.Label(label=f"Starts {clock(span[0])}, {clock(span[1] - span[0])} long", xalign=0,
                             css_classes=["secondary", "tnum"]))
        row.append(col)
        play = Gtk.Button(label="Play from here", css_classes=["flat"])
        play.connect("clicked", lambda b: self.win.play(it, *self.win.track_picks(it["title"]), button=b,
                                                         chapter=n))
        row.append(play)
        click = Gtk.GestureClick()
        click.connect("pressed", self._clicked, row, n)
        row.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key, n)
        row.add_controller(keys)
        return row, thumb

    def _clicked(self, gesture, _n_press, x, y, row, n):
        if not _in_button(row.pick(x, y, Gtk.PickFlags.DEFAULT), row):
            self._pick(n, bool(gesture.get_current_event_state() & Gdk.ModifierType.SHIFT_MASK))

    def _key(self, _c, keyval, _code, state, n):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._pick(n, bool(state & Gdk.ModifierType.SHIFT_MASK))
            return True
        return False

    def _pick(self, n, extend):
        """Click sets the start, shift-click the end: the chapters between are the range."""
        if extend and self.range:
            a = self.range[0]
            self._set_range((min(a, n), max(a, n)))
        else:
            self._set_range((n, n))

    def _set_range(self, rng):
        self.range = rng
        if rng:
            it = self.item
            start, end = chapter_span(it, rng[0])[0], chapter_span(it, rng[1])[1]
            self.range_lbl.set_text(f"{range_label(*rng)} selected, {clock(end - start)}")
        self.range_bar.set_visible(bool(rng))
        for n, row, _thumb in self.chapters:
            inside = bool(rng) and rng[0] <= n <= rng[1]
            (row.add_css_class if inside else row.remove_css_class)("in-range")
