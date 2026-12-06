"""GTK4 + libadwaita UI: run(app) builds the window and runs the application until it quits."""
import os
import signal

# cairo: ~107 MB resident vs ~170 MB with gl (vulkan ~130 MB); the 120 MB target needs it.
os.environ.setdefault("GSK_RENDERER", "cairo")
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from ..app import load_settings, save_settings  # noqa: E402
from .window import Window  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMES = {"system": Adw.ColorScheme.DEFAULT, "light": Adw.ColorScheme.FORCE_LIGHT,
           "dark": Adw.ColorScheme.FORCE_DARK}


def _set_theme(action, value):
    theme = value.get_string()
    action.set_state(value)
    Adw.StyleManager.get_default().set_color_scheme(SCHEMES[theme])
    settings = load_settings()
    settings["theme"] = theme
    save_settings(settings)


def _startup(gapp):
    sm = Adw.StyleManager.get_default()
    theme = load_settings()["theme"]
    action = Gio.SimpleAction.new_stateful("theme", GLib.VariantType.new("s"), GLib.Variant.new_string(theme))
    action.connect("activate", _set_theme)
    gapp.add_action(action)
    sm.set_color_scheme(SCHEMES[theme])
    display = Gdk.Display.get_default()
    light = Gtk.CssProvider()
    light.load_from_path(os.path.join(HERE, "style.css"))
    dark = Gtk.CssProvider()
    dark.load_from_path(os.path.join(HERE, "dark.css"))
    # Above libadwaita's own colours (its named colours sit at lower priorities); dark sits above light.
    Gtk.StyleContext.add_provider_for_display(display, light, Gtk.STYLE_PROVIDER_PRIORITY_USER)

    def follow_dark(*_):  # the dark tokens override the light ones while dark is on
        if sm.get_dark():
            Gtk.StyleContext.add_provider_for_display(display, dark, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        else:
            Gtk.StyleContext.remove_provider_for_display(display, dark)

    sm.connect("notify::dark", follow_dark)
    follow_dark()


def run(app):
    gapp = Adw.Application(application_id="io.github.voxvoltera.yadr")
    gapp.connect("startup", _startup)
    gapp.connect("activate", lambda a: (a.get_active_window() or Window(a, app)).present())
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, gapp.quit)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, gapp.quit)
    gapp.run([])
