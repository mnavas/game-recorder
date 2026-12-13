"""Render the app (simulated card, dark mode, 2x) into assets/screenshots/.

    GDK_SCALE=2 python3 tools/make_screenshots.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["GAMEREC_FAKE"] = "1"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from gamerec import app as appmod, config  # noqa: E402

OUT = ROOT / "assets" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)
rec = Path(tempfile.mkdtemp(prefix="gamerec-shots-", dir=Path.home() / ".cache"))
stream = rec / "stream.ts"

config.Settings.save = lambda self: None
config.Settings.load = classmethod(lambda cls: cls(
    folder=str(rec), name="zelda-night", platform="Custom (RTMP)",
    custom_url="file:" + str(stream), mic_enabled=False))
config.get_stream_key = lambda platform: ""
appmod.short_path = lambda p: "~/Videos/Game Recorder"
appmod.Window.toast = lambda self, *a, **k: False          # no toasts in shots
appmod.APP_ID = "io.github.mnavas.GameRecorder.Shots"

app = appmod.App()


def snap(name, widget=None):
    w = app.win
    scale = 2
    width, height = w.get_width(), w.get_height()
    snapshot = Gtk.Snapshot()
    snapshot.scale(scale, scale)
    Gtk.WidgetPaintable.new(w).snapshot(snapshot, width, height)
    tex = w.get_native().get_renderer().render_texture(snapshot.to_node(), None)
    tex.save_to_png(str(OUT / f"{name}.png"))
    print("saved", OUT / f"{name}.png", f"({scale}x)", flush=True)


def settings_shot():
    # show the Twitch variant in the settings screenshot
    app.win.platform_row.set_selected(0)
    app.win.key_row.set_text("live_000000000_xxxxxxxxxxxxxxxx")
    app.activate_action("settings", None)


steps = [
    (2.5, lambda: Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)),
    (1.0, lambda: snap("ready")),
    (0.2, lambda: app.activate_action("record-toggle", None)),
    (0.2, lambda: app.activate_action("live-toggle", None)),
    (3.0, lambda: app.activate_action("marker", None)),
    (3.0, lambda: app.activate_action("marker", None)),
    (6.0, lambda: snap("recording-live")),
    (0.2, lambda: app.activate_action("pause-toggle", None)),
    (1.5, lambda: snap("paused")),
    (0.2, lambda: app.activate_action("live-toggle", None)),
    (0.5, lambda: app.activate_action("record-toggle", None)),
    (5.0, lambda: snap("saved")),
    (0.2, settings_shot),
    (1.2, lambda: snap("settings")),
    (0.3, lambda: app.quit()),
]


def run(i=0):
    if i < len(steps):
        delay, fn = steps[i]
        GLib.timeout_add(int(delay * 1000), lambda: (fn(), run(i + 1), False)[-1])
    return False


GLib.idle_add(run)
app.run([sys.argv[0]])
import shutil  # noqa: E402
shutil.rmtree(rec, ignore_errors=True)
