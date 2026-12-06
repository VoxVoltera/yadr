"""The selection bar at the bottom of the window, and the export job list under the disc map."""
from gi.repository import Gtk

from .rows import clock, long_time


class SelectionBar(Gtk.Revealer):
    def __init__(self, win):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_UP, transition_duration=220)
        self.win = win
        box = Gtk.Box(spacing=12, css_classes=["bar"])
        self.label = Gtk.Label(xalign=0, hexpand=True, css_classes=["tnum"])
        export = Gtk.Button(label="Export selected…", css_classes=["laser-fill"])
        export.connect("clicked", lambda _b: win.export_selected())
        select_all = Gtk.Button(label="Select all", css_classes=["flat"])
        select_all.connect("clicked", lambda _b: win.select(win.shown_titles(), True))
        clear = Gtk.Button(label="Clear", css_classes=["flat"])
        clear.connect("clicked", lambda _b: win.clear_selection())
        for w in (self.label, export, select_all, clear):
            box.append(w)
        self.set_child(box)

    def update(self):
        titles = self.win.selected
        total = sum(self.win.by_title[t]["duration"] for t in titles)
        self.label.set_text(f"{len(titles)} selected, {long_time(total)}")
        self.set_reveal_child(bool(titles))


def status_text(j):
    if j["status"] == "running":
        parts = [f"Exporting, {round(j['progress'] * 100)} %"]
        if j["speed"]:
            parts.append(j["speed"].replace("x", "×"))
        if j["eta"] is not None:
            parts.append(f"{clock(j['eta'])} left")
        return ", ".join(parts)
    if j["status"] == "failed":
        return f"Failed: {j['error']}"
    return {"queued": "Queued", "done": "Done"}[j["status"]]


class JobRow(Gtk.Box):
    """One export job: its name, a status line with its text buttons, and the progress line while it runs.
    Updated in place on every poll, never rebuilt."""

    def __init__(self, win, dismiss):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["job-row"])
        self.win, self.job_id = win, None
        self.name = Gtk.Label(xalign=0, wrap=True, css_classes=["job-name"])
        self.status = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["secondary", "tnum"])
        self.cancel = Gtk.Button(label="Cancel", css_classes=["flat"])
        self.cancel.connect("clicked", lambda _b: win._background(lambda: win.app.cancel_job(self.job_id)))
        self.reveal = Gtk.Button(label="Show in folder", css_classes=["flat"])
        self.reveal.connect("clicked", lambda _b: win._background(lambda: win.app.reveal_job(self.job_id)))
        self.dismiss = Gtk.Button(label="Dismiss", css_classes=["flat"])
        self.dismiss.connect("clicked", lambda _b: dismiss(self.job_id))
        line = Gtk.Box(spacing=4)
        for w in (self.status, self.cancel, self.reveal, self.dismiss):
            line.append(w)
        self.bar = Gtk.ProgressBar(css_classes=["thin"])
        for w in (self.name, line, self.bar):
            self.append(w)

    def update(self, j):
        self.job_id = j["id"]
        self.name.set_text(j["name"])
        self.status.set_text(status_text(j))
        running = j["status"] == "running"
        self.bar.set_visible(running)
        if running:
            self.bar.set_fraction(j["progress"])
        self.cancel.set_visible(j["status"] in ("queued", "running"))
        self.reveal.set_visible(j["status"] == "done")
        self.dismiss.set_visible(j["status"] in ("done", "failed"))


class JobList(Gtk.Box):
    """Every export job except cancelled ones, newest first. Dismissed jobs are hidden here."""

    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win, self.rows, self.order, self.dismissed = win, {}, [], set()

    def update(self, jobs):
        shown = [j for j in reversed(jobs) if j["status"] != "cancelled" and j["id"] not in self.dismissed]
        for j in shown:
            if j["id"] not in self.rows:
                self.rows[j["id"]] = JobRow(self.win, self._dismiss)
            self.rows[j["id"]].update(j)
        ids = [j["id"] for j in shown]
        if ids != self.order:  # jobs came, went or were dismissed: reorder the same rows
            self.order = ids
            while child := self.get_first_child():
                self.remove(child)
            for jid in ids:
                self.append(self.rows[jid])
        self.set_visible(bool(ids))

    def _dismiss(self, jid):
        self.dismissed.add(jid)
        self.update(self.win.jobs)
