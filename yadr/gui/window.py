"""The main window: header, disc map column, content column, the bars, and the 1 s poll that keeps it in step with the
backend."""
import threading

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .bars import JobList, SelectionBar
from .discmap import DiscMap, disc_items
from .export import ExportSheet
from .panel import DetailPanel
from .rows import CollectionRow, ItemRow, MovieBlock, OtherSection, Thumb, leaf_titles, texture, thumb_size
from .toolbar import Toolbar

STATUS_TEXT = {
    "nodrive": "No DVD drive found. Connect one and it'll show up here.",
    "nodisc": "Insert a DVD.",
    "scanning": "Reading the disc…",
}
STATUS_TITLE = {"nodrive": "No drive", "nodisc": "No disc", "scanning": "Reading the disc…",
                "error": "Couldn't read the disc"}
LENGTH_OK = (lambda d: True, lambda d: d < 300, lambda d: 300 <= d <= 1200, lambda d: d > 1200)
POLL_MS = 1000
PLAY_FEEDBACK_MS = 1500
COLUMN_MAX = 760


class Column(Gtk.Box):
    """The content column: left-aligned, 760 px natural width, and it shrinks (never grows) when the window does."""

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return 0, COLUMN_MAX, -1, -1
        return super().do_measure(orientation, for_size)


class Window(Adw.ApplicationWindow):
    """`overlay` holds the content column (toolbar above the scroller) and the detail panel. `bottom` holds the
    selection bar; the job list sits under the disc map. The extras list (flat or nested) sits under the toolbar's gap."""

    def __init__(self, gapp, app):
        super().__init__(application=gapp, title="YADR", default_width=1180, default_height=780)
        self.set_size_request(900, 600)
        self.app = app
        self.disc, self.disc_id, self.names, self.by_title = None, "", {}, {}  # disc_id "" = not built yet
        self.jobs, self.chapter_ready = [], {}
        self.selected = set()   # title numbers chosen for export; survives polls, filters and sorts
        self.export_dir = "~/Videos"  # the last export folder, for the session
        self.movie = None
        self.flat_items, self.flat_row, self.flat_shown = [], {}, []
        self.flashing = {}      # Play buttons showing "Opening mpv" -> their real label
        self.rows = []          # widgets with .title, .hot_widget and refresh()
        self.thumbs = []        # (title, Thumb)
        self.thumb_titles = set()
        self.toasts = Adw.ToastOverlay()
        self.discmap = DiscMap(self._on_map_hover)
        self._build_chrome()
        self._poll()
        GLib.timeout_add(POLL_MS, self._poll)

    def _build_chrome(self):
        self.title_lbl = Gtk.Label(xalign=0, css_classes=["disc-title"])
        self.sub_lbl = Gtk.Label(xalign=0, css_classes=["disc-sub"])
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        titles.append(self.title_lbl)
        titles.append(self.sub_lbl)
        header = Adw.HeaderBar()
        header.set_show_title(False)
        header.pack_start(titles)
        menu = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Menu", menu_model=self._theme_menu())
        header.pack_end(menu)
        self.eject_btn = Gtk.Button(label="Eject")
        self.eject_btn.connect("clicked", lambda _b: self._background(self.app.eject))
        header.pack_end(self.eject_btn)

        caption = Gtk.Label(label="Rings show where each video sits on the disc.", xalign=0, wrap=True,
                            css_classes=["caption"])
        self.joblist = JobList(self)
        jobs = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        jobs.set_child(self.joblist)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        left.set_margin_start(24)
        left.set_margin_end(24)
        left.set_margin_top(24)
        left.append(self.discmap)
        left.append(caption)
        left.append(jobs)

        self.status_lbl = Gtk.Label(xalign=0, wrap=True, css_classes=["secondary"])
        retry = Gtk.Button(label="Try again", halign=Gtk.Align.START)
        retry.connect("clicked", lambda _b: self.app.rescan())
        self.retry_btn = retry
        self.status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.status_box.append(self.status_lbl)
        self.status_box.append(retry)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=32)
        column = Column(orientation=Gtk.Orientation.VERTICAL, spacing=0, margin_top=24, margin_bottom=24,
                        margin_start=24, margin_end=24, halign=Gtk.Align.START)
        column.append(self.status_box)
        column.append(self.list_box)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scroller.set_child(column)
        # The toolbar is outside the scroller, so it stays at the top of the column while the list scrolls.
        self.toolbar = Toolbar(self._apply_view)
        self.toolbar_row = Column(orientation=Gtk.Orientation.VERTICAL, margin_start=24, margin_end=24,
                                  margin_top=24, halign=Gtk.Align.START)
        self.toolbar_row.append(self.toolbar)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        content.append(self.toolbar_row)
        content.append(scroller)
        self.panel = DetailPanel(self)
        self.overlay = Gtk.Overlay()
        self.overlay.set_child(content)
        self.overlay.add_overlay(self.panel)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True)
        body.append(left)
        body.append(self.overlay)
        self.selbar = SelectionBar(self)
        self.bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.bottom.append(self.selbar)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(body)
        root.append(self.bottom)
        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(root)
        self.toasts.set_child(view)
        self.set_content(self.toasts)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    @staticmethod
    def _theme_menu():
        section = Gio.Menu()
        for label, value in (("Follow system", "system"), ("Light", "light"), ("Dark", "dark")):
            section.append(label, f"app.theme::{value}")
        menu = Gio.Menu()
        menu.append_section("Theme", section)
        return menu

    def _on_key(self, _c, keyval, _code, _state):
        if keyval == Gdk.KEY_Escape and self.panel.is_open():
            self.panel.close()
            return True
        return False

    # poll ---------------------------------------------------------------
    def _poll(self):
        st = self.app.state()
        scan = st["scan"]
        disc, status = scan["disc"], scan["status"]
        running = next((j for j in st["jobs"] if j["status"] == "running"), None)
        self.jobs, self.chapter_ready = st["jobs"], st["chapterThumbs"]
        self.discmap.set_scanning(status == "scanning")
        self.discmap.set_reading(running)
        self.eject_btn.set_sensitive(bool(st["drives"]))
        changed = st["names"] != self.names
        self.names = st["names"]
        self._status(disc, status, scan["error"])
        disc_id = disc["id"] if disc else None
        if disc_id != self.disc_id:  # rows are built once per disc; status changes don't rebuild them
            self.disc_id = disc_id
            self._build(disc)
        elif changed:
            self._refresh()
        new = set(st["thumbs"]) - self.thumb_titles
        for title, thumb in self.thumbs:
            if title in new:
                self.load_thumb(thumb, title)
        self.thumb_titles |= new
        self.joblist.update(self.jobs)
        self.panel.refresh()
        return True

    def _status(self, disc, status, error):
        """Header and status texts, updated on every poll (cheap when nothing changed)."""
        self.title_lbl.set_text(disc["title"] if disc else "YADR")
        self.sub_lbl.set_text(self._subtitle(disc, status))
        self.status_lbl.set_text(f"Couldn't read the disc: {error}" if status == "error" else STATUS_TEXT.get(status, ""))
        self.retry_btn.set_visible(status == "error")
        self.status_box.set_visible(disc is None)
        self.list_box.set_visible(disc is not None)

    def _build(self, disc):
        """Rebuild the map and the list for a new disc (or none)."""
        self.panel.close()
        self.disc = disc
        self.toolbar_row.set_visible(disc is not None)
        self.by_title = {i["title"]: i for i in disc_items(disc)} if disc else {}
        self.selected &= set(self.by_title)
        self.rows, self.thumbs, self.thumb_titles, self.movie = [], [], set(), None
        texture.cache_clear()
        self.discmap.set_disc(disc, self._label_of)
        while child := self.list_box.get_first_child():
            self.list_box.remove(child)
        if disc:
            self._fill_list(disc)
        self._refresh()

    def _subtitle(self, disc, status):
        if not disc:
            return STATUS_TITLE.get(status, "")
        kind = "Movie disc" if disc["kind"] == "movie" else "Bonus disc"
        hidden = {o["title"] for o in disc["other"]}
        shown = len({i["title"] for i in disc_items(disc)} - hidden)
        return f"{kind}, {disc['standard']}. {disc['titleCount']} titles on the disc, {shown} shown."

    def _fill_list(self, disc):
        box = self.list_box
        if disc["movie"]:
            self.movie = MovieBlock(self, disc["movie"])
            box.append(self.movie)
        else:
            box.append(Gtk.Label(label="This disc has no feature film. Everything on it is listed under Extras.",
                                 xalign=0, wrap=True))
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        section.append(self._extras_heading())
        nested = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        first = next((i for i, e in enumerate(disc["extras"]) if e["type"] == "collection"), None)
        for i, e in enumerate(disc["extras"]):
            nested.append(CollectionRow(self, e, i == first) if e["type"] == "collection" else ItemRow(self, e))
        self.flat_items, seen = [], set()  # the flat list: every exportable item once, parts deduplicated
        movie = [disc["movie"]["main"], *disc["movie"]["versions"]] if disc["movie"] else []
        for e in [*movie, *disc["extras"]]:
            for it in [e, *e.get("parts", [])]:
                if it["exportable"] and it["title"] not in seen:
                    seen.add(it["title"])
                    self.flat_items.append(it)
        self.flat_row = {}  # built on first use: most discs are only ever shown nested
        self.flat_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.flat_empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.flat_empty.append(Gtk.Label(label="Nothing matches.", xalign=0, css_classes=["secondary"]))
        clear = Gtk.Button(label="Clear filters", halign=Gtk.Align.START)
        clear.connect("clicked", lambda _b: self.toolbar.reset())
        self.flat_empty.append(clear)
        flat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        flat.append(self.flat_rows)
        flat.append(self.flat_empty)
        self.flat_shown = []
        self.extras_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=150)
        self.extras_stack.add_named(nested, "nested")
        self.extras_stack.add_named(flat, "flat")
        section.append(self.extras_stack)
        box.append(section)
        if disc["other"]:
            box.append(OtherSection(self, disc["other"]))

    def _extras_heading(self):
        head = Gtk.Box(spacing=12)
        head.append(Gtk.Label(label="Extras", xalign=0, hexpand=True, css_classes=["heading"]))
        export = Gtk.Button(label="Export all extras…", css_classes=["flat"])
        export.connect("clicked", lambda _b: self.export_titles(self.extras_titles()))
        head.append(export)
        return head

    def _apply_view(self):
        """The flat list while a filter, search or non-default sort is on, else the nested view. Flat rows are
        reordered only when their order changes, so keyboard focus stays where it is."""
        if not self.disc:
            return
        t = self.toolbar
        flat = t.active()
        self.extras_stack.set_visible_child_name("flat" if flat else "nested")
        q = t.search.get_text().strip().casefold()
        keys = (lambda i: i["title"], lambda i: -i["duration"], lambda i: i["duration"],
                lambda i: self.name_of(i).casefold())
        shown = sorted((i for i in self.flat_items
                        if q in self.name_of(i).casefold() and LENGTH_OK[t.length](i["duration"])),
                       key=keys[t.sort.get_selected()]) if flat else []
        self.flat_empty.set_visible(flat and not shown)
        if shown != self.flat_shown:
            self.flat_shown = shown
            while child := self.flat_rows.get_first_child():
                self.flat_rows.remove(child)
            for it in shown:
                if it["title"] not in self.flat_row:
                    self.flat_row[it["title"]] = ItemRow(self, it)
                self.flat_rows.append(self.flat_row[it["title"]])

    def _refresh(self):
        for r in self.rows:
            r.refresh()
        self._apply_view()
        self.selbar.update()
        (self.add_css_class if self.selected else self.remove_css_class)("selecting")

    # names, thumbs, labels ---------------------------------------------------
    def name_of(self, item):
        return self.names.get(str(item["title"]), item["defaultName"])

    def _label_of(self, title):
        item = self.by_title.get(title)
        return self.name_of(item) if item else ""

    def thumb(self, item, width):
        """A thumbnail widget for item, registered so the poll can fill it in when its jpg appears."""
        t = Thumb(item["title"], thumb_size(item, width))
        self.thumbs.append((item["title"], t))
        self.load_thumb(t, item["title"])
        return t

    def load_thumb(self, thumb, title):
        if self.disc:
            thumb.show(self.app.thumb_path(self.disc["id"], title))

    def _on_map_hover(self, title):
        for r in self.rows:
            if title is not None and r.title == title:
                r.hot_widget.add_css_class("yadr-hot")
            else:
                r.hot_widget.remove_css_class("yadr-hot")

    # selection ---------------------------------------------------------------
    def select(self, titles, on):
        """Adds or removes titles from the export selection. Only exportable titles are kept."""
        titles = {t for t in titles if t in self.by_title and self.by_title[t]["exportable"]}
        self.selected = (self.selected | titles) if on else (self.selected - titles)
        self._refresh()

    def clear_selection(self):
        self.selected = set()
        self._refresh()

    def shown_titles(self):
        """The titles the list shows now, collections standing for their parts (exportable only)."""
        movie = [self.disc["movie"]["main"], *self.disc["movie"]["versions"]] if self.disc["movie"] else []
        items = self.flat_shown if self.toolbar.active() else [*movie, *self.disc["extras"]]
        return [t for i in items for t in leaf_titles(i) if self.by_title[t]["exportable"]]

    def extras_titles(self):
        return list(dict.fromkeys(t for e in self.disc["extras"] for t in leaf_titles(e)
                                  if self.by_title[t]["exportable"]))

    def export_titles(self, titles):
        items = [self.by_title[t] for t in sorted(set(titles))]
        if items:
            return ExportSheet(self, items)

    def export_selected(self):
        return self.export_titles(self.selected)

    def track_picks(self, title):
        """The movie block's audio and subtitle choice when it shows this title; otherwise the defaults."""
        if self.movie and self.movie.title == title:
            return self.movie.picks()
        return None, None

    # actions ------------------------------------------------------------
    def toast(self, msg):
        self.toasts.add_toast(Adw.Toast(title=msg))

    def _background(self, fn, done=None):
        """Run a backend call that can wait off the main thread; errors come back as a toast."""
        def work():
            try:
                result = fn()
            except Exception as e:
                GLib.idle_add(self.toast, str(e) or type(e).__name__)
                return
            if done:
                GLib.idle_add(done, result)
        threading.Thread(target=work, daemon=True).start()

    def play(self, item, audio=None, sub=None, button=None, chapter=None):
        self.discmap.spin_up(item["title"])
        if button and button not in self.flashing:  # a second click keeps the first label
            self.flashing[button] = button.get_label()
            button.set_label("Opening mpv")
            GLib.timeout_add(PLAY_FEEDBACK_MS, self._restore_label, button)
        self._background(lambda: self.app.play(item["title"], audio=audio, sub=sub, chapter=chapter))

    def _restore_label(self, button):
        button.set_label(self.flashing.pop(button))
        return False

    def rename(self, title, name):
        try:
            self.names = self.app.rename(title, name)
        except Exception as e:
            self.toast(str(e))
        self._refresh()

    def open_export(self, item, chapters=None):
        return ExportSheet(self, [item], chapters)

    def open_details(self, item, opener=None):
        self.panel.open(item, opener)
