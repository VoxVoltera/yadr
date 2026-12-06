"""The toolbar above the extras list: search, length chips and sort. It only reports changes; the window decides what
the list shows."""
from gi.repository import Gtk

LENGTHS = ("All", "Under 5 min", "5 to 20 min", "Over 20 min")
SORTS = ("Disc order", "Longest first", "Shortest first", "Name")


class Toolbar(Gtk.Box):
    def __init__(self, on_change):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10, css_classes=["toolbar"])
        self.on_change, self.length = on_change, 0
        top = Gtk.Box(spacing=12)
        self.set_hexpand(True)
        self.search = Gtk.SearchEntry(placeholder_text="Search names", hexpand=True, width_request=240)
        self.search.connect("search-changed", lambda _e: on_change())
        top.append(self.search)
        self.sort = Gtk.DropDown.new_from_strings(SORTS)
        self.sort.set_tooltip_text("Sort")
        self.sort.connect("notify::selected", lambda *_: on_change())
        top.append(self.sort)
        self.append(top)
        chips = Gtk.Box(spacing=6)
        group = None
        self.chips = []
        for i, label in enumerate(LENGTHS):
            chip = Gtk.ToggleButton(label=label, css_classes=["chip"])
            chip.set_group(group)
            group = group or chip
            chip.connect("toggled", self._chip, i)
            self.chips.append(chip)
            chips.append(chip)
        self.chips[0].set_active(True)
        self.append(chips)

    def _chip(self, chip, i):
        if chip.get_active():
            self.length = i
            self.on_change()

    def active(self):
        """True when a search, a length filter or a non-default sort is on (the list then goes flat)."""
        return bool(self.search.get_text().strip()) or self.length != 0 or self.sort.get_selected() != 0

    def reset(self):
        self.search.set_text("")
        self.chips[0].set_active(True)
        self.sort.set_selected(0)
