"""The disc map: a cairo disc with one ring per title, and its motion. All motion runs in one tick callback
that removes itself when nothing is moving."""
import math

import cairo
from gi.repository import Adw, GLib, Gtk

TAU = 2 * math.pi
SIZE = 340
SCAN_W = TAU / 8     # rad/s while scanning (one turn per 8 s)
TURN_W = TAU / 4     # while a job reads (one turn per 4 s, like a drive)
SPIN_W = TAU * 2     # Play: 2 rev/s, then coast
SPIN_S = 0.6         # Play: seconds at full spin before the coast
FLASH_S = 0.6        # Play: the played title's rings flash once
DRAW_S = 0.6         # ready: rings draw outward from the hub
RIPPLE_S = 0.25      # hover ripple


def rgb(hex_):
    return tuple(int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5))


DATA = [rgb(c) for c in ("#A9D6DE", "#C7B2E3", "#EBD7A2", "#B3DEC6")]
THEMES = {
    False: {"laser": rgb("#D3172A"), "ink": rgb("#1A1E28"), "graphite": rgb("#5A6070"), "alpha": 1.0,
            "unwritten": (1, 1, 1, .45), "hub": (1, 1, 1, .55), "ring": (*rgb("#5A6070"), .25)},
    True: {"laser": rgb("#F0505C"), "ink": rgb("#E7E9ED"), "graphite": rgb("#9BA1AE"), "alpha": 1.0,
           "unwritten": (*rgb("#9BA1AE"), .2), "hub": (1, 1, 1, .2), "ring": (*rgb("#9BA1AE"), .5)},
}


def disc_items(disc):
    m = disc["movie"]
    top = [m["main"], *m["versions"]] if m else []
    return top + disc["extras"] + [p for e in disc["extras"] for p in e.get("parts", [])] + disc["other"]


def _annulus(c, cx, cy, r0, r1):
    c.new_path()
    c.arc(cx, cy, r1, 0, TAU)
    c.arc_negative(cx, cy, r0, TAU, 0)
    c.close_path()


def _grad(t):
    """Colour at fraction t of the turn: the conic gradient of the data side, one stop per quarter."""
    x = t * len(DATA)
    i = int(x) % len(DATA)
    f = x - int(x)
    return tuple(p + (q - p) * f for p, q in zip(DATA[i], DATA[(i + 1) % len(DATA)]))


def _pos(exts, progress):
    """Sector reached after `progress` of a title's extents have been read, in disc order."""
    left = progress * sum(b - a for a, b in exts)
    for a, b in exts:
        if left <= b - a:
            return a + left
        left -= b - a
    return exts[-1][1] if exts else None


class DiscMap(Gtk.DrawingArea):
    """Highlights come from outside: set_row (row hover/focus), pin (open detail panel), set_reading (a running
    job). Hovering the map itself calls on_hover(title), so the window can highlight the row."""

    def __init__(self, on_hover):
        super().__init__()
        self.on_hover = on_hover
        self.disc, self.label_of = None, None
        self.rings = {}              # title -> [(first sector, end sector)]
        self.angle = self.omega = 0.0
        self.last = 0.0
        self.tick_id = 0
        self.until = 0.0             # short one-shot animations run until this time
        self.spin_until = 0.0
        self.scanning = False
        self.reading = None          # (title, progress) of the running job
        self.dot = 0.0               # laser dot opacity, eased toward the reading state
        self.draw_t0 = None          # when the rings started drawing in
        self.flash = self.ripple = None   # (title, start time)
        self.hover = self.row = self.pinned = None
        self.base = None             # (key, surface): the data side, cached per size and theme
        self.set_content_width(SIZE)
        self.set_content_height(SIZE)
        self.set_draw_func(self._draw)
        self.set_accessible_role(Gtk.AccessibleRole.PRESENTATION)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda _c, x, y: self._set_hover(self._hit(x, y)))
        motion.connect("leave", lambda _c: self._set_hover(None))
        self.add_controller(motion)
        Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.queue_draw())

    # public -------------------------------------------------------------
    def set_disc(self, disc, label_of):
        """disc=None shows the dashed empty disc. label_of(title) names a title for the tooltip."""
        self._set_hover(None)
        self.disc, self.label_of = disc, label_of
        self.rings = {}
        for it in disc_items(disc) if disc else []:
            if it["extents"] and it["title"] not in self.rings:
                self.rings[it["title"]] = [(a, b + 1) for a, b in it["extents"]]
        self.reading = None
        self.row = self.pinned = None
        now = self._now()
        self.draw_t0 = now if disc and self._anim() else None
        if self.draw_t0:
            self._after(DRAW_S)
        self._kick()

    def set_scanning(self, on):
        if on != self.scanning:
            self.scanning = on
            self._kick()

    def set_reading(self, job):
        reading = (job["title"], job["progress"]) if job else None
        if reading == self.reading:
            return
        self.reading = reading
        if not self._anim():
            self.dot = 1.0 if job else 0.0
        self._kick()

    def spin_up(self, title):
        if self._anim():
            now = self._now()
            self.spin_until = now + SPIN_S
            self.flash = (title, now)
            self._after(max(SPIN_S, FLASH_S))
            self._kick()

    def set_row(self, title):
        self.row = title
        self.queue_draw()

    def pin(self, title):
        self.pinned = title
        self.queue_draw()

    # hover ----------------------------------------------------------------
    def _hit(self, x, y):
        if self.disc is None:
            return None
        cx, cy, ri, ro = self._geo(self.get_width(), self.get_height())
        r = math.hypot(x - cx, y - cy)
        if not ri <= r <= ro:
            return None
        cap, span = self.disc["capacitySectors"], ro * ro - ri * ri
        s = (r * r - ri * ri) / span * cap
        tol = 1.5 * 2 * r * cap / span  # 1.5 px either side of the ring
        best = None
        for title, exts in self.rings.items():
            if any(a - tol <= s <= b + tol for a, b in exts):
                width = sum(b - a for a, b in exts)
                if best is None or width < best[0]:  # the smallest title under the pointer wins
                    best = (width, title)
        return best[1] if best else None

    def _set_hover(self, title):
        if title == self.hover:
            return
        self.hover = title
        if title is not None and self._anim():
            self.ripple = (title, self._now())
            self._after(RIPPLE_S)
        self.set_tooltip_text(self.label_of(title) if title is not None else None)
        self.on_hover(title)
        self._kick()

    # motion -----------------------------------------------------------------
    @staticmethod
    def _now():
        return GLib.get_monotonic_time() / 1e6

    def _anim(self):
        return bool(self.get_settings().get_property("gtk-enable-animations"))

    def _after(self, dur):
        self.until = max(self.until, self._now() + dur)

    def _kick(self):
        self.queue_draw()
        if not self.tick_id:
            self.last = 0.0
            self.tick_id = self.add_tick_callback(self._on_tick)

    def _on_tick(self, _widget, _clock):
        now = self._now()
        dt = min(0.05, now - self.last) if self.last else 0.0
        self.last = now
        anim = self._anim()
        want = SCAN_W if self.scanning else TURN_W if self.reading else 0.0
        goal = 1.0 if self.reading else 0.0
        if anim:
            if now < self.spin_until:  # Play: ease in from rest to 2 rev/s over 600 ms
                u = 1 - (self.spin_until - now) / SPIN_S
                self.omega = SPIN_W * u * u
            else:
                k = 6.0 if want > self.omega else 4.5  # coast: about 1.4 s to a stop
                self.omega += (want - self.omega) * (1 - math.exp(-k * dt))
            self.angle = (self.angle + self.omega * dt) % TAU
            self.dot += (goal - self.dot) * min(1.0, 6 * dt)
        else:
            self.omega, self.dot = 0.0, goal
        self.queue_draw()
        busy = anim and (self.scanning or self.reading or abs(self.omega) > 0.01
                         or abs(self.dot - goal) > 0.01 or now < self.until)
        if busy:
            return True
        self.tick_id = 0
        return False

    # drawing ----------------------------------------------------------------
    def _geo(self, w, h):
        ro = min(w, h) / 2 - 6
        return w / 2, h / 2, ro * 0.34, ro  # centre x, y, data inner radius, outer radius

    def _r(self, s, ri, ro):
        """Radius of sector s: DVD data spirals outward from the hub."""
        return math.sqrt(ri * ri + (ro * ro - ri * ri) * s / self.disc["capacitySectors"])

    def _grow(self, r0, ri, ro, now):
        """Draw-in progress of a band starting at radius r0; outer rings start later."""
        if self.draw_t0 is None:
            return 1.0
        x = min(1.0, max(0.0, (now - self.draw_t0 - 0.25 * (r0 - ri) / (ro - ri)) / 0.35))
        return 1 - (1 - x) ** 3

    @staticmethod
    def _pulse(slot, title, now, dur):
        """0..1..0 over a one-shot animation for this title, else 0."""
        if slot and slot[0] == title and now < slot[1] + dur:
            return math.sin(math.pi * (now - slot[1]) / dur)
        return 0.0

    def _draw(self, _area, cr, w, h):
        cx, cy, ri, ro = self._geo(w, h)
        th = THEMES[Adw.StyleManager.get_default().get_dark()]
        cr.save()
        cr.translate(cx, cy)
        cr.rotate(self.angle)
        cr.translate(-cx, -cy)
        if self.disc is None:
            cr.set_dash([4, 5])
            cr.set_line_width(1.2)
            cr.set_source_rgba(*th["graphite"], .6)
            cr.arc(cx, cy, ro - 1, 0, TAU)
            cr.stroke()
            cr.arc(cx, cy, ri, 0, TAU)
            cr.stroke()
            cr.restore()
            return
        cr.set_source_surface(self._base_for(w, h, th, ri, ro), 0, 0)
        cr.paint()
        cr.restore()
        self._draw_rings(cr, cx, cy, ri, ro, th, self._now())
        self._draw_dot(cr, cx, cy, ri, ro, th)

    def _base_for(self, w, h, th, ri, ro):
        """The data side with the hub and the unwritten band. It is drawn once per size and theme."""
        dark = th is THEMES[True]
        key = (w, h, dark, self.disc["usedSectors"], self.disc["capacitySectors"])
        if not self.base or self.base[0] != key:
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
            c = cairo.Context(surf)
            cx, cy = w / 2, h / 2
            used = self._r(self.disc["usedSectors"], ri, ro)
            _annulus(c, cx, cy, used, ro)
            c.set_source_rgba(*th["unwritten"])
            c.fill()
            n = 180
            step = TAU / n
            for i in range(n):  # cairo has no conic gradient: thin wedges
                a0 = -math.pi / 2 + i * step
                a1 = a0 + step + 0.02
                c.new_path()
                c.arc(cx, cy, used, a0, a1)
                c.arc_negative(cx, cy, ri, a1, a0)
                c.close_path()
                c.set_source_rgba(*_grad((i + .5) / n), th["alpha"])
                c.fill()
            sheen = cairo.RadialGradient(cx, cy, ri, cx, cy, ro)
            sheen.add_color_stop_rgba(0, 1, 1, 1, 0)
            sheen.add_color_stop_rgba(1, 1, 1, 1, .06)
            _annulus(c, cx, cy, ri, used)
            c.set_source(sheen)
            c.fill()
            _annulus(c, cx, cy, ri * .3, ri)  # hub: translucent ring with a hairline edge around the hole
            c.set_source_rgba(*th["hub"])
            c.fill()
            c.arc(cx, cy, ri, 0, TAU)
            c.set_source_rgba(*th["ink"], .25)
            c.set_line_width(.75)
            c.stroke()
            self.base = (key, surf)
        return self.base[1]

    def _draw_rings(self, cr, cx, cy, ri, ro, th, now):
        for title, exts in self.rings.items():
            hot = title in (self.hover, self.row, self.pinned)
            col = (*th["laser"], 1.0) if hot else th["ring"]
            reading = self.reading and self.reading[0] == title
            if reading:
                col = (*th["laser"], .28)
            flash = self._pulse(self.flash, title, now, FLASH_S)
            if flash:
                col = (*th["laser"], max(col[3], flash))
            swell = 2 * self._pulse(self.ripple, title, now, RIPPLE_S)
            plain = not (hot or reading or flash or swell)
            pos = _pos(exts, self.reading[1]) if reading else None
            for a, b in exts:
                r0 = self._r(a, ri, ro)
                r1 = self._r(b, ri, ro)
                p = self._grow(r0, ri, ro, now)
                lo = ri + (r0 - ri) * p - swell / 2
                hi = max(ri + (r1 - ri) * p + swell / 2, lo + 1.5)
                cr.set_source_rgba(*col)
                if plain:  # idle rings are hairlines at the band edges, so the data side keeps its colour
                    cr.set_line_width(1)
                    for r in (lo, hi):
                        cr.arc(cx, cy, r, 0, TAU)
                        cr.stroke()
                else:
                    _annulus(cr, cx, cy, lo, hi)
                    cr.fill()
                if pos is not None and a < pos:  # the part already read: solid laser
                    _annulus(cr, cx, cy, r0, self._r(min(b, pos), ri, ro))
                    cr.set_source_rgba(*th["laser"], 1.0)
                    cr.fill()

    def _draw_dot(self, cr, cx, cy, ri, ro, th):
        """The pickup: a laser dot on the right-hand axis, fixed in screen space, over the reading title."""
        if self.dot < .01 or not self.reading or self.reading[0] not in self.rings:
            return
        pos = _pos(self.rings[self.reading[0]], self.reading[1])
        x, y = cx + self._r(pos, ri, ro), cy
        glow = cairo.RadialGradient(x, y, 0, x, y, 10)
        glow.add_color_stop_rgba(0, *th["laser"], .5 * self.dot)
        glow.add_color_stop_rgba(1, *th["laser"], 0)
        cr.set_source(glow)
        cr.arc(x, y, 10, 0, TAU)
        cr.fill()
        cr.set_source_rgba(*th["laser"], self.dot)
        cr.arc(x, y, 3, 0, TAU)
        cr.fill()
