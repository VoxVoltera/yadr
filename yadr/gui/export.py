"""The export sheet (spec 3, 4.4, 4.5): one video, or a batch of several, in an Adw.Dialog. Errors stay in the sheet."""
from gi.repository import Adw, GLib, Gtk

from ..app import ApiError, chapter_span
from .panel import range_label
from .rows import audio_text, clock, sub_text

QUALITY = (
    ("original", "Original", "Exact copy of the DVD video. Fastest, largest (about {gb})."),
    ("h264", "Smaller (H.264)", "Re-encoded, plays everywhere. Slower."),
    ("h265", "Smallest (H.265)", "Re-encoded, about half the H.264 size. Slowest."),
)


def _language_options(items, key):
    """(language key, label) over the items' tracks, in first-seen order. Unlabeled tracks have the key ''."""
    seen = {}
    for it in items:
        for t in it[key]:
            k = t.get("lang") or ""
            seen.setdefault(k, t["language"] if k else "Unlabeled")
    return list(seen.items())


def _checks(options):
    """Checkboxes, all on, as (key, CheckButton) pairs."""
    return [(key, Gtk.CheckButton(label=label, active=True)) for key, label in options]


class ExportSheet(Adw.Dialog):
    def __init__(self, win, items, rng=None):
        batch = len(items) > 1
        title = f"Export {len(items)} videos" if batch else f"Export “{win.name_of(items[0])}”"
        super().__init__(title=title, content_width=460)
        self.win, self.items, self.batch, self.single = win, items, batch, items[0]
        self.rng = None if batch else rng  # (first, last) chapters, single mode only
        self.quality_rows, self.audio_rows, self.sub_rows = [], [], []
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(self._build())
        self.set_child(view)
        self.present(win)

    def _build(self):
        sheet = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["sheet"])  # paints the whole dialog body
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24,
                      margin_start=24, margin_end=24)
        sheet.append(box)
        if self.batch:
            box.append(self._file_list())
        else:
            box.append(self._name_field())
            box.append(self._range_row())
        box.append(self._quality())
        if self.batch:
            box.append(self._group("Audio languages", _language_options(self.items, "audio"), self.audio_rows))
            box.append(self._group("Subtitle languages", _language_options(self.items, "subs"), self.sub_rows))
        else:
            box.append(self._group("Audio tracks", [(a["id"], audio_text(a)) for a in self.single["audio"]],
                                   self.audio_rows))
            box.append(self._group("Subtitles", [(s["id"], sub_text(s)) for s in self.single["subs"]],
                                   self.sub_rows))
        box.append(self._folder_field())
        self.error = Gtk.Label(xalign=0, wrap=True, css_classes=["error"], visible=False)
        box.append(self.error)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _b: self.close())
        submit = Gtk.Button(label="Export", css_classes=["laser-fill"])
        submit.connect("clicked", lambda _b: self._submit())
        buttons.append(cancel)
        buttons.append(submit)
        box.append(buttons)
        return sheet

    @staticmethod
    def _heading(text):
        return Gtk.Label(label=text, xalign=0, css_classes=["sub-heading"])

    def _file_list(self):
        names = Gtk.Label(label="\n".join(f"{self.win.name_of(it)}.mkv" for it in self.items), xalign=0)
        scroll = Gtk.ScrolledWindow(propagate_natural_height=True, max_content_height=160,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(names)
        return scroll

    def _name_field(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(self._heading("File name"))
        row = Gtk.Box(spacing=6)
        self.name_entry = Gtk.Entry(hexpand=True, text=self._default_name())
        row.append(self.name_entry)
        row.append(Gtk.Label(label=".mkv", css_classes=["secondary"]))
        box.append(row)
        return box

    def _default_name(self):
        base = self.win.name_of(self.single)
        if not self.rng:
            return base
        return f"{base} (chapters {self.rng[0]}–{self.rng[1]})"

    def _range_row(self):
        """The Range line: shown only when a chapter range is set, with 'Whole video' to drop it."""
        box = Gtk.Box(spacing=12)
        label = ""
        if self.rng:
            a, b = self.rng
            label = f"{range_label(a, b)} ({clock(self._range_length())})"
        box.append(Gtk.Label(label=label, xalign=0, hexpand=True, css_classes=["tnum"]))
        whole = Gtk.Button(label="Whole video", css_classes=["flat"])
        whole.connect("clicked", lambda _b: self._whole_video(box))
        box.append(whole)
        box.set_visible(bool(self.rng))
        return box

    def _range_length(self):
        a, b = self.rng
        return chapter_span(self.single, b)[1] - chapter_span(self.single, a)[0]

    def _whole_video(self, box):
        self.rng = None
        box.set_visible(False)
        self.name_entry.set_text(self._default_name())
        self._update_sizes()

    def _quality(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.append(self._heading("Quality"))
        group = None
        for value, title, text in QUALITY:
            row = Gtk.CheckButton(group=group, active=group is None)
            group = group or row
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            body.append(Gtk.Label(label=title, xalign=0))
            desc = Gtk.Label(xalign=0, wrap=True, css_classes=["secondary"])
            body.append(desc)
            row.set_child(body)
            self.quality_rows.append((value, row, desc, text))
            box.append(row)
        self._update_sizes()
        return box

    def _update_sizes(self):
        """The original-quality line names the size: the whole video, or the chapter range's share of it."""
        if self.rng:
            share = self._range_length() / self.single["duration"]
            size = self.single["sizeBytes"] * share
        else:
            size = sum(it["sizeBytes"] for it in self.items)
        for _value, _row, desc, text in self.quality_rows:
            desc.set_text(text.format(gb=f"{size / 1e9:.1f} GB"))

    def _group(self, title, options, rows):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(self._heading(title))
        if not options:
            box.append(Gtk.Label(label="None on these titles.", xalign=0, css_classes=["secondary"]))
        checks = _checks(options)
        for _key, check in checks:
            box.append(check)
        rows.extend(checks)
        return box

    def _folder_field(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(self._heading("Folder"))
        row = Gtk.Box(spacing=8)
        self.folder = Gtk.Entry(hexpand=True, text=self.win.export_dir)
        choose = Gtk.Button(label="Choose…")
        choose.connect("clicked", lambda _b: Gtk.FileDialog().select_folder(self.win, None, self._folder_chosen))
        row.append(self.folder)
        row.append(choose)
        box.append(row)
        return box

    def _folder_chosen(self, dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:  # cancelled
            return
        self.folder.set_text(folder.get_path())

    def _bodies(self):
        """One export request per item. Batch items get the chosen language tracks, or all their audio if none match."""
        folder = self.folder.get_text().strip()
        quality = next(v for v, row, _d, _t in self.quality_rows if row.get_active())
        audio = [k for k, c in self.audio_rows if c.get_active()]
        subs = [k for k, c in self.sub_rows if c.get_active()]
        if not self.batch:
            return [dict(title=self.single["title"], quality=quality, audio=audio, subs=subs, folder=folder,
                         filename=self.name_entry.get_text().strip(), chapters=list(self.rng) if self.rng else None)]
        bodies = []
        for it in self.items:
            mine = [t["id"] for t in it["audio"] if (t.get("lang") or "") in audio] or [t["id"] for t in it["audio"]]
            bodies.append(dict(title=it["title"], quality=quality, audio=mine, folder=folder,
                               subs=[t["id"] for t in it["subs"] if (t.get("lang") or "") in subs],
                               filename=self.win.name_of(it), chapters=None))
        return bodies

    def _submit(self):
        bodies = self._bodies()
        queued = 0
        try:
            for body in bodies:
                self.win.app.export(**body)
                queued += 1
        except ApiError as e:
            msg = f"Export failed: {e}"
            self.error.set_text(f"Queued {queued} of {len(bodies)}. {msg}" if self.batch else msg)
            self.error.set_visible(True)
            return
        self.win.export_dir = bodies[0]["folder"]
        self.close()
        if self.batch:
            self.win.clear_selection()
            self.win.toast(f"Queued {queued} exports")
