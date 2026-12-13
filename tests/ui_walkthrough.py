"""Drive the real window with a simulated card and save PNG snapshots.

    python3 tests/ui_walkthrough.py OUTDIR

Uses a temporary recordings folder and a separate application id, so it
doesn't touch your settings, recordings or a running Game Recorder.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["GAMEREC_FAKE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk  # noqa: E402

from gamerec import app as appmod, config  # noqa: E402

out = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
out.mkdir(parents=True, exist_ok=True)
rec_dir = Path(tempfile.mkdtemp(prefix="gamerec-ui-"))

config.Settings.save = lambda self: None            # don't overwrite real settings
_orig_load = config.Settings.load
config.Settings.load = classmethod(lambda cls: cls(folder=str(rec_dir), name="walkthrough"))
appmod.APP_ID = "io.github.mnavas.GameRecorder.Test"

app = appmod.App()


def snap(name):
    w = app.win
    paintable = Gtk.WidgetPaintable.new(w)
    width, height = w.get_width(), w.get_height()
    snapshot = Gtk.Snapshot()
    paintable.snapshot(snapshot, width, height)
    node = snapshot.to_node()
    tex = w.get_native().get_renderer().render_texture(node, None)
    tex.save_to_png(str(out / f"{name}.png"))
    print("snapshot", out / f"{name}.png", flush=True)


steps = [
    (2.5, lambda: snap("1-ready")),
    (0.2, lambda: app.activate_action("settings", None)),
    (1.0, lambda: snap("1b-settings")),
    (0.2, lambda: app.win.prefs.close()),
    (0.8, lambda: app.activate_action("settings", None)),
    (1.0, lambda: snap("1c-settings-again")),
    (0.2, lambda: app.win.prefs.close()),
    (0.5, lambda: app.activate_action("record-toggle", None)),
    (4.0, lambda: snap("2-recording")),
    (0.2, lambda: app.activate_action("marker", None)),
    (1.5, lambda: app.activate_action("screenshot", None)),
    (1.0, lambda: snap("3-marker-toast")),
    (0.2, lambda: app.activate_action("pause-toggle", None)),
    (1.5, lambda: snap("4-paused")),
    (0.2, lambda: app.activate_action("pause-toggle", None)),
    (3.0, lambda: app.activate_action("record-toggle", None)),
    (0.6, lambda: snap("5-saving")),
    (4.0, lambda: snap("6-saved")),
    (0.5, lambda: app.quit()),
]


def run(i=0):
    if i >= len(steps):
        return False
    delay, fn = steps[i]

    def go():
        fn()
        run(i + 1)
        return False
    GLib.timeout_add(int(delay * 1000), go)
    return False


GLib.idle_add(run)
app.run([sys.argv[0]])
print("recordings:", sorted(p.name for p in rec_dir.rglob("*") if p.is_file()))
