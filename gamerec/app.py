"""Game Recorder: a remote control window for the Elgato HD60 S."""
from __future__ import annotations

import shutil
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import config, device, engine  # noqa: E402

APP_ID = "io.github.mnavas.GameRecorder"

QUALITY_KEYS = ["high", "standard", "light"]
QUALITY_LABELS = ["High quality", "Standard", "Light on CPU"]
STREAM_KEYS = list(engine.STREAM_QUALITIES)
STREAM_LABELS = ["720p · 60 fps · 4.5 Mbps", "1080p · 30 fps · 6 Mbps", "1080p · 60 fps · 6 Mbps"]
PLATFORM_KEYS = list(config.PLATFORMS)

# command-line switches (for GNOME keyboard shortcuts) -> actions
CLI_ACTIONS = {
    "--toggle-record": "record-toggle",
    "--toggle-pause": "pause-toggle",
    "--marker": "marker",
    "--screenshot": "screenshot",
    "--toggle-live": "live-toggle",
}

CSS = """
.remote { padding: 18px 12px 14px 12px; }
.timer { font-size: 46px; font-weight: 800; font-feature-settings: "tnum"; letter-spacing: 1px; }
.timer.dim { opacity: .35; }
.pill { border-radius: 999px; padding: 3px 12px; font-weight: 800; font-size: 0.8em; letter-spacing: 1px; }
.pill.idle { background: alpha(currentColor, .10); }
.pill.notready { background: alpha(currentColor, .10); opacity: .7; }
.pill.rec { background: #e01b24; color: white; }
.pill.paused { background: #e5a50a; color: #1e1e1e; }
.pill.saving { background: #3584e4; color: white; }
.pill.live { background: #9141ac; color: white; }
.pill.connecting { background: alpha(#9141ac, .35); }
.round { border-radius: 999px; min-width: 60px; min-height: 60px; padding: 0; }
.round.big { min-width: 84px; min-height: 84px; }
.round.rec { background: #e01b24; color: white; }
.round.rec:hover { background: #c01c28; }
.round.stop { background: #e01b24; color: white; }
.round.stop:hover { background: #c01c28; }
.btn-label { font-size: 0.85em; opacity: .8; }
.dot { min-width: 12px; min-height: 12px; border-radius: 999px; }
.dot.ok { background: #2ec27e; }
.dot.warn { background: #e5a50a; }
.dot.error { background: #e01b24; }
.live-btn { border-radius: 999px; padding: 8px 22px; font-weight: 700; }
"""


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB", "MB") else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def short_path(p: str) -> str:
    home = str(Path.home())
    return "~" + p[len(home):] if p.startswith(home) else p


class RemoteButton(Gtk.Box):
    """Round icon button with a caption underneath."""

    def __init__(self, icon: str, label: str, action: str, big: bool = False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                         halign=Gtk.Align.CENTER, valign=Gtk.Align.END)
        self.button = Gtk.Button(action_name=action, halign=Gtk.Align.CENTER)
        self.button.add_css_class("round")
        if big:
            self.button.add_css_class("big")
        self.image = Gtk.Image(icon_name=icon, pixel_size=34 if big else 24)
        self.button.set_child(self.image)
        self.label = Gtk.Label(label=label)
        self.label.add_css_class("btn-label")
        self.append(self.button)
        self.append(self.label)

    def set(self, icon: str, label: str, tooltip: str = "") -> None:
        self.image.set_from_icon_name(icon)
        self.label.set_label(label)
        self.button.set_tooltip_text(tooltip or label)


class Window(Adw.ApplicationWindow):
    def __init__(self, app: "App"):
        super().__init__(application=app, title="Game Recorder", default_width=440,
                         default_height=720)
        self.app = app
        self.s = app.settings
        self.eng = app.engine
        self.dev = device.DeviceStatus()
        self._mics: list[device.AudioSource] = []
        self._outputs: list[device.AudioSource] = []
        self._recent_rows: list[Adw.ActionRow] = []
        self._slow_since: float | None = None
        self._loading_driver = False

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append("Open recordings folder", "app.open-folder")
        menu.append("Start Elgato (load driver)", "app.start-elgato")
        menu.append("Keyboard shortcuts", "app.shortcuts")
        menu.append("About Game Recorder", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Menu"))
        gear = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="Settings (Ctrl+,)",
                          action_name="app.settings")
        header.pack_end(gear)
        view.add_top_bar(header)

        self.banner = Adw.Banner(button_label="Recover")
        self.banner.connect("button-clicked", self._on_recover)
        view.add_top_bar(self.banner)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                       margin_top=12, margin_bottom=24, margin_start=12, margin_end=12)
        clamp = Adw.Clamp(maximum_size=560, child=page)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp,
                                      vexpand=True)
        view.set_content(scroller)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        page.append(self._build_device())
        page.append(self._build_remote())
        page.append(self._build_name())
        page.append(self._build_recent())

        self.prefs = Adw.PreferencesDialog(title="Settings", search_enabled=False)
        ppage = Adw.PreferencesPage()
        ppage.add(self._build_recording_settings())
        ppage.add(self._build_stream_settings())
        self.prefs.add(ppage)
        self._update_summary()

        self.connect("close-request", self._on_close)
        self._refresh_recent()
        self._check_unfinished()
        self._refresh_mics()
        self._refresh_outputs()
        GLib.timeout_add(250, self._tick)
        threading.Thread(target=self._device_loop, daemon=True).start()

    # ------------------------------------------------------------- sections
    def _build_device(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup(title="Capture card")
        self.dev_row = Adw.ActionRow(title="Elgato HD60 S", subtitle="Checking…")
        self.dev_dot = Gtk.Box(valign=Gtk.Align.CENTER)
        self.dev_dot.add_css_class("dot")
        self.dev_dot.add_css_class("warn")
        self.dev_row.add_prefix(self.dev_dot)
        self.start_btn = Gtk.Button(label="Start Elgato", valign=Gtk.Align.CENTER,
                                    action_name="app.start-elgato", visible=False)
        self.start_btn.add_css_class("suggested-action")
        self.start_btn.add_css_class("pill")
        self.dev_row.add_suffix(self.start_btn)
        self.dev_spinner = Adw.Spinner(visible=False)
        self.dev_row.add_suffix(self.dev_spinner)
        group.add(self.dev_row)
        return group

    def _build_remote(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("card")
        card.add_css_class("remote")

        pills = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.state_pill = Gtk.Label(label="READY")
        self.state_pill.add_css_class("pill")
        self.live_pill = Gtk.Label(label="", visible=False)
        self.live_pill.add_css_class("pill")
        pills.append(self.state_pill)
        pills.append(self.live_pill)
        card.append(pills)

        self.timer = Gtk.Label(label="00:00:00")
        self.timer.add_css_class("timer")
        self.timer.add_css_class("dim")
        card.append(self.timer)

        self.info = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER)
        self.info.add_css_class("dim-label")
        self.info.add_css_class("caption")
        card.append(self.info)

        row = Gtk.Box(spacing=14, halign=Gtk.Align.CENTER, margin_top=10)
        self.b_shot = RemoteButton("camera-photo-symbolic", "Screenshot", "app.screenshot")
        self.b_pause = RemoteButton("media-playback-pause-symbolic", "Pause", "app.pause-toggle")
        self.b_rec = RemoteButton("media-record-symbolic", "Record", "app.record-toggle", big=True)
        self.b_mark = RemoteButton("bookmark-new-symbolic", "Marker", "app.marker")
        self.b_live = RemoteButton("network-transmit-symbolic", "Go Live", "app.live-toggle")
        for b in (self.b_shot, self.b_pause, self.b_rec, self.b_mark, self.b_live):
            row.append(b)
        self.b_rec.button.add_css_class("rec")
        card.append(row)

        self.hint = Gtk.Label(label="Ctrl+R record/stop · Ctrl+P pause · Ctrl+M marker",
                              margin_top=4)
        self.hint.add_css_class("dim-label")
        self.hint.add_css_class("caption")
        card.append(self.hint)
        return card

    def _build_recording_settings(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup(title="Recording")

        self.folder_row = Adw.ActionRow(title="Save to", subtitle=short_path(self.s.folder))
        self.folder_row.set_subtitle_selectable(True)
        b = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER,
                       tooltip_text="Open folder")
        b.add_css_class("flat")
        b.connect("clicked", lambda *_: self.app.activate_action("open-folder", None))
        self.folder_row.add_suffix(b)
        ch = Gtk.Button(label="Change…", valign=Gtk.Align.CENTER)
        ch.connect("clicked", self._choose_folder)
        self.folder_row.add_suffix(ch)
        group.add(self.folder_row)

        self.quality_row = Adw.ComboRow(title="Quality", model=Gtk.StringList.new(QUALITY_LABELS))
        self.quality_row.set_selected(QUALITY_KEYS.index(self.s.quality)
                                      if self.s.quality in QUALITY_KEYS else 1)
        self.quality_row.connect("notify::selected", self._on_quality)
        self._on_quality(self.quality_row)
        group.add(self.quality_row)

        self.mic_switch = Adw.SwitchRow(title="Microphone commentary",
                                        subtitle="Your voice, as a separate audio track",
                                        active=self.s.mic_enabled)
        self.mic_switch.connect("notify::active", self._on_mic_switch)
        group.add(self.mic_switch)
        self.mic_row = Adw.ComboRow(title="Microphone", model=Gtk.StringList(),
                                    visible=self.s.mic_enabled)
        self.mic_row.connect("notify::selected", self._on_mic_selected)
        group.add(self.mic_row)

        self.desk_switch = Adw.SwitchRow(title="Computer sound",
                                         subtitle="Friends on Discord or a call, and anything else this PC "
                                                  "plays, as its own audio track",
                                         active=self.s.desktop_enabled)
        self.desk_switch.connect("notify::active", self._on_desk_switch)
        group.add(self.desk_switch)
        self.desk_row = Adw.ComboRow(title="Record from", model=Gtk.StringList(),
                                     subtitle="Default follows whatever speakers or headphones you use",
                                     visible=self.s.desktop_enabled)
        self.desk_row.connect("notify::selected", self._on_desk_selected)
        group.add(self.desk_row)

        self.split_switch = Adw.SwitchRow(
            title="Save voices as separate .mp3 files",
            subtitle="Mic and computer sound saved beside the video, lined up with it "
                     "for editing. Off: extra tracks inside the video",
            active=self.s.split_audio)
        self.split_switch.connect("notify::active", lambda r, *_: self._set("split_audio", r.get_active()))
        group.add(self.split_switch)
        self._update_split_visible()
        return group

    def _update_split_visible(self):
        if hasattr(self, "split_switch"):
            self.split_switch.set_visible(self.s.mic_enabled or self.s.desktop_enabled)

    def _build_name(self) -> Gtk.Widget:
        self.name_group = Adw.PreferencesGroup(title="Next recording")
        self.name_row = Adw.EntryRow(title="Name (added to the file name)", text=self.s.name)
        self.name_row.connect("changed", lambda r: self._set("name", r.get_text()))
        self.name_group.add(self.name_row)
        return self.name_group

    def _update_summary(self):
        q = QUALITY_LABELS[QUALITY_KEYS.index(self.s.quality)] if self.s.quality in QUALITY_KEYS else ""
        mic = "mic on" if self._mic() else "mic off"
        pc = " · PC sound on" if self._desktop() else ""
        mp3 = " · voices as .mp3" if self.s.split_audio and (self._mic() or self._desktop()) else ""
        self.name_group.set_description(f"{short_path(self.s.folder)} · {q} · {mic}{pc}{mp3}")

    def _build_stream_settings(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup(
            title="Live streaming",
            description="Streams while recording. If the connection drops, the recording keeps going.")
        self.platform_row = Adw.ComboRow(title="Platform", model=Gtk.StringList.new(PLATFORM_KEYS))
        self.platform_row.set_selected(PLATFORM_KEYS.index(self.s.platform)
                                       if self.s.platform in PLATFORM_KEYS else 0)
        self.platform_row.connect("notify::selected", self._on_platform)
        group.add(self.platform_row)
        self.url_row = Adw.EntryRow(title="Server URL (rtmp://…)", text=self.s.custom_url)
        self.url_row.connect("changed", lambda r: self._set("custom_url", r.get_text()))
        group.add(self.url_row)
        self.key_row = Adw.PasswordEntryRow(title="Stream key", show_apply_button=True)
        self.key_row.connect("apply", self._on_key_apply)
        group.add(self.key_row)
        self.squality_row = Adw.ComboRow(title="Stream quality",
                                         model=Gtk.StringList.new(STREAM_LABELS))
        self.squality_row.set_selected(STREAM_KEYS.index(self.s.stream_quality)
                                       if self.s.stream_quality in STREAM_KEYS else 0)
        self.squality_row.connect(
            "notify::selected",
            lambda r, *_: self._set("stream_quality", STREAM_KEYS[r.get_selected()]))
        group.add(self.squality_row)
        self._on_platform(self.platform_row)
        return group

    def _build_recent(self) -> Gtk.Widget:
        self.recent_group = Adw.PreferencesGroup(title="Recent recordings")
        self.recent_empty = Adw.ActionRow(title="No recordings yet")
        self.recent_empty.add_css_class("dim-label")
        self.recent_group.add(self.recent_empty)
        return self.recent_group

    # ------------------------------------------------------------ settings
    def _set(self, key: str, value) -> None:
        setattr(self.s, key, value)
        self.s.save()
        if key in ("folder", "quality", "mic_enabled", "mic_source", "desktop_enabled",
                   "desktop_source", "split_audio") and hasattr(self, "name_group"):
            self._update_summary()

    def _on_quality(self, row, *_):
        key = QUALITY_KEYS[row.get_selected()]
        self._set("quality", key)
        _, _, gbh = engine.QUALITIES[key]
        sub = {"high": "Best picture, biggest files", "standard": "Good picture, medium files",
               "light": "Uses less CPU (pick this if frames drop)"}[key]
        row.set_subtitle(f"{sub} · up to ~{gbh} GB per hour")

    def _choose_folder(self, *_):
        dlg = Gtk.FileDialog(title="Save recordings to",
                             initial_folder=Gio.File.new_for_path(self.s.folder))

        def done(d, res):
            try:
                f = d.select_folder_finish(res)
            except GLib.Error:
                return
            if f and f.get_path():
                self._set("folder", f.get_path())
                self.folder_row.set_subtitle(short_path(f.get_path()))
                self._refresh_recent()
                self._check_unfinished()
        dlg.select_folder(self, None, done)  # noqa

    def _refresh_mics(self):
        def work():
            mics = device.microphones()
            GLib.idle_add(self._set_mics, mics)
        threading.Thread(target=work, daemon=True).start()

    def _set_mics(self, mics):
        self._mics = mics
        model = Gtk.StringList.new([m.label for m in mics] or ["No microphone found"])
        self._mic_updating = True
        self.mic_row.set_model(model)
        idx = next((i for i, m in enumerate(mics) if m.name == self.s.mic_source), 0)
        self.mic_row.set_selected(idx)
        self._mic_updating = False
        if mics and not self.s.mic_source:
            self._set("mic_source", mics[idx].name)
        self._apply_engine_mic()

    def _on_mic_switch(self, row, *_):
        self._set("mic_enabled", row.get_active())
        self.mic_row.set_visible(row.get_active())
        self._update_split_visible()
        if row.get_active():
            self._refresh_mics()
        self._apply_engine_mic()

    def _on_mic_selected(self, row, *_):
        if getattr(self, "_mic_updating", False) or not self._mics:
            return
        i = row.get_selected()
        if 0 <= i < len(self._mics):
            self._set("mic_source", self._mics[i].name)
        self._apply_engine_mic()

    def _mic(self) -> str | None:
        return self.s.mic_source if (self.s.mic_enabled and self.s.mic_source) else None

    def _apply_engine_mic(self):
        self.eng.mic = self._mic()
        self.eng.desktop = self._desktop()

    # computer sound (what the speakers play: Discord, calls…)
    def _refresh_outputs(self):
        def work():
            outs = device.speaker_outputs()
            GLib.idle_add(self._set_outputs, outs)
        threading.Thread(target=work, daemon=True).start()

    def _set_outputs(self, outs):
        self._outputs = outs
        labels = ["Default output"] + [o.label for o in outs]
        self._desk_updating = True
        self.desk_row.set_model(Gtk.StringList.new(labels))
        idx = next((i + 1 for i, o in enumerate(outs) if o.name == self.s.desktop_source), 0)
        self.desk_row.set_selected(idx)
        self._desk_updating = False
        self._apply_engine_mic()

    def _on_desk_switch(self, row, *_):
        self._set("desktop_enabled", row.get_active())
        self.desk_row.set_visible(row.get_active())
        self._update_split_visible()
        if row.get_active():
            self._refresh_outputs()
        self._apply_engine_mic()

    def _on_desk_selected(self, row, *_):
        if getattr(self, "_desk_updating", False):
            return
        i = row.get_selected()
        self._set("desktop_source", self._outputs[i - 1].name if 1 <= i <= len(self._outputs) else "")
        self._apply_engine_mic()

    def _desktop(self) -> str | None:
        if not self.s.desktop_enabled:
            return None
        return self.s.desktop_source or device.DEFAULT_MONITOR

    def _on_platform(self, row, *_):
        plat = PLATFORM_KEYS[row.get_selected()]
        self._set("platform", plat)
        self.url_row.set_visible(config.PLATFORMS[plat] == "")
        self.key_row.set_text(config.get_stream_key(plat))

    def _on_key_apply(self, row):
        try:
            config.set_stream_key(self.s.platform, row.get_text().strip())
            self.toast("Stream key saved in your keyring")
        except GLib.Error as e:
            self.toast(f"Could not save the key: {e.message}")

    # -------------------------------------------------------------- actions
    def record_toggle(self):
        if self.eng.finalizing:
            self.toast("Still saving the last recording…")
            return
        if self.eng.recording:
            self.eng.stop_recording()
            self.toast("Saving…")
            return
        if not device.FAKE and not self.dev.ready:
            level, title, detail = self.dev.summary()
            self.toast(f"Can't record: {title}. {detail}")
            return
        self.s.name = self.name_row.get_text()
        self.s.save()
        try:
            final = self.eng.start_recording(self.s.folder, self.s.name, self.s.quality, self._mic(),
                                             self._desktop(), split_audio=self.s.split_audio)
            self._slow_since = None
            self.toast(f"Recording to {final.name}")
        except Exception as e:  # noqa: BLE001
            self.toast(f"Could not start: {e}")

    def pause_toggle(self):
        if not self.eng.recording:
            return
        if self.eng.paused:
            self.eng.resume()
        else:
            self.eng.pause()

    def marker(self):
        t = self.eng.add_marker()
        if t is not None:
            n = len(self.eng.session.markers) if self.eng.session else 0
            self.toast(f"Marker {n} at {engine.hms(t)}")

    def screenshot(self):
        def work():
            try:
                p = self.eng.screenshot(self.s.folder, self.s.name)
                GLib.idle_add(self.toast, f"Screenshot saved: {p.name}", str(p))
            except Exception as e:  # noqa: BLE001
                GLib.idle_add(self.toast, f"Screenshot failed: {e}")
        threading.Thread(target=work, daemon=True).start()

    def live_toggle(self):
        if self.eng.live_url:
            self.eng.stop_live()
            self.toast("Stream ended")
            return
        if not device.FAKE and not self.dev.ready:
            level, title, detail = self.dev.summary()
            self.toast(f"Can't go live: {title}. {detail}")
            return
        key = self.key_row.get_text().strip()
        if key and key != config.get_stream_key(self.s.platform):
            config.set_stream_key(self.s.platform, key)
        url = self.s.stream_url(key)
        if not url or (config.PLATFORMS.get(self.s.platform) and not key):
            self.toast("Add your stream key under Live streaming first")
            return
        self._apply_engine_mic()
        try:
            self.eng.go_live(url, self.s.stream_quality)
            self.toast(f"Connecting to {self.s.platform}…")
        except Exception as e:  # noqa: BLE001
            self.toast(f"Could not go live: {e}")

    def start_elgato(self):
        if self._loading_driver:
            return
        self._loading_driver = True
        self.dev_spinner.set_visible(True)
        self.start_btn.set_sensitive(False)

        def work():
            ok, out = device.load_driver()
            GLib.idle_add(done, ok, out)

        def done(ok, out):
            self._loading_driver = False
            self.dev_spinner.set_visible(False)
            self.start_btn.set_sensitive(True)
            if ok:
                self.toast("Elgato driver started")
            elif out == "Cancelled":
                self.toast("Cancelled")
            else:
                self.toast("Could not start the driver: " + (out.splitlines()[-1] if out else "error"))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ updates
    def _device_loop(self):
        n = 0
        while True:
            st = device.status(check_audio=(n % 3 == 0), in_use=self.eng.busy)
            if n % 3 != 0:
                st.game_audio = self.dev.game_audio
            GLib.idle_add(self._update_device, st)
            n += 1
            time.sleep(2)

    def _update_device(self, st: device.DeviceStatus):
        self.dev = st
        level, title, detail = st.summary()
        if st.ready and st.signal and not st.game_audio:
            detail += " · no HDMI audio source found"
        for c in ("ok", "warn", "error"):
            self.dev_dot.remove_css_class(c)
        self.dev_dot.add_css_class(level)
        self.dev_row.set_title(f"Elgato HD60 S — {title}")
        self.dev_row.set_subtitle(detail)
        self.start_btn.set_visible(st.usb_present and not st.driver_loaded)
        return False

    def _tick(self):
        e = self.eng
        rec, paused, saving, live = e.recording, e.paused, e.finalizing, bool(e.live_url)

        # pills
        for c in ("idle", "notready", "rec", "paused", "saving"):
            self.state_pill.remove_css_class(c)
        if rec and paused:
            self.state_pill.set_label("❚❚  PAUSED")
            self.state_pill.add_css_class("paused")
        elif rec:
            blink = int(time.monotonic() * 2) % 2 == 0
            self.state_pill.set_label(("●" if blink else "○") + "  REC")
            self.state_pill.add_css_class("rec")
        elif saving:
            self.state_pill.set_label("SAVING…")
            self.state_pill.add_css_class("saving")
        elif self.dev.ready or device.FAKE:
            self.state_pill.set_label("READY")
            self.state_pill.add_css_class("idle")
        else:
            self.state_pill.set_label("NOT READY")
            self.state_pill.add_css_class("notready")

        for c in ("live", "connecting"):
            self.live_pill.remove_css_class(c)
        self.live_pill.set_visible(live)
        if live:
            if e.live_state == "live":
                self.live_pill.set_label(f"●  LIVE {engine.hms(e.live_seconds())}")
                self.live_pill.add_css_class("live")
            else:
                self.live_pill.set_label("RECONNECTING…" if e.live_state == "retrying" else "CONNECTING…")
                self.live_pill.add_css_class("connecting")

        # timer + info line
        secs = e.rec_seconds()
        self.timer.set_label(engine.hms(secs))
        if rec and not paused:
            self.timer.remove_css_class("dim")
        else:
            self.timer.add_css_class("dim")
        self.info.set_label(self._info_text(rec, paused, secs))

        # buttons
        if rec:
            self.b_rec.set("media-playback-stop-symbolic", "Stop", "Stop and save (Ctrl+R)")
            self.b_rec.button.remove_css_class("rec")
            self.b_rec.button.add_css_class("stop")
        else:
            self.b_rec.set("media-record-symbolic", "Record", "Start recording (Ctrl+R)")
            self.b_rec.button.remove_css_class("stop")
            self.b_rec.button.add_css_class("rec")
        if paused:
            self.b_pause.set("media-playback-start-symbolic", "Resume", "Resume (Ctrl+P)")
        else:
            self.b_pause.set("media-playback-pause-symbolic", "Pause", "Pause (Ctrl+P)")
        self.b_live.set("media-playback-stop-symbolic" if live else "network-transmit-symbolic",
                        "End stream" if live else "Go Live",
                        "End the live stream (Ctrl+L)" if live else "Start streaming (Ctrl+L)")
        a = self.app
        a.lookup_action("pause-toggle").set_enabled(rec)
        a.lookup_action("marker").set_enabled(rec and not paused)
        a.lookup_action("record-toggle").set_enabled(not saving)

        # lock settings that can't change mid-session
        for w in (self.quality_row, self.mic_switch, self.mic_row, self.folder_row, self.name_row,
                  self.desk_switch, self.desk_row, self.split_switch):
            w.set_sensitive(not rec and not saving)
        for w in (self.platform_row, self.url_row, self.key_row, self.squality_row):
            w.set_sensitive(not live)
        return True

    def _info_text(self, rec: bool, paused: bool, secs: float) -> str:
        parts = []
        e = self.eng
        if rec:
            size = e.rec_bytes()
            parts.append(human_size(size) if size > 0 else "starting…")
            if not paused and e.busy:
                fps = e.fps()
                if fps:
                    parts.append(f"{fps:.0f} fps")
                if fps and fps < e._rate * 0.95 and secs > 5:
                    self._slow_since = self._slow_since or time.monotonic()
                else:
                    self._slow_since = None
            if e.session and e.session.markers:
                parts.append(f"{len(e.session.markers)} marker{'s' * (len(e.session.markers) > 1)}")
        try:
            free = shutil.disk_usage(self.s.folder).free
            rate = (e.rec_bytes() / secs) if (rec and secs > 30) else \
                engine.QUALITIES[self.s.quality][2] * 1e9 / 3600
            parts.append(f"{human_size(free)} free (≈ {free / rate / 3600:.0f} h)")
        except (OSError, ZeroDivisionError):
            pass
        text = " · ".join(parts)
        if self._slow_since and time.monotonic() - self._slow_since > 5:
            text += "\n⚠ Dropping frames: try Quality → Light on CPU next time"
        return text

    def _refresh_recent(self):
        for r in self._recent_rows:
            self.recent_group.remove(r)
        self._recent_rows = []
        folder = Path(self.s.folder)
        files = sorted(folder.glob("*.mkv"), key=lambda p: p.stat().st_mtime, reverse=True)[:5] \
            if folder.is_dir() else []
        self.recent_empty.set_visible(not files)
        for f in files:
            st = f.stat()
            row = Adw.ActionRow(title=GLib.markup_escape_text(f.stem),
                                subtitle=f"{datetime.fromtimestamp(st.st_mtime):%d %b %H:%M} · "
                                         f"{human_size(st.st_size)}")
            play = Gtk.Button(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text="Play")
            play.add_css_class("flat")
            play.connect("clicked", lambda _b, p=f: Gtk.FileLauncher.new(
                Gio.File.new_for_path(str(p))).launch(self, None, None, None))
            show = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER,
                              tooltip_text="Show in folder")
            show.add_css_class("flat")
            show.connect("clicked", lambda _b, p=f: Gtk.FileLauncher.new(
                Gio.File.new_for_path(str(p))).open_containing_folder(self, None, None, None))
            row.add_suffix(play)
            row.add_suffix(show)
            self.recent_group.add(row)
            self._recent_rows.append(row)

    # -------------------------------------------------------- recovery
    def _check_unfinished(self):
        self._unfinished = engine.find_unfinished(self.s.folder)
        current = self.eng.session.parts_dir if self.eng.session else None
        self._unfinished = [d for d in self._unfinished if d != current]
        if self._unfinished:
            n = len(self._unfinished)
            self.banner.set_title(f"{n} recording{'s' * (n > 1)} didn't finish saving "
                                  "(the app was closed or crashed)")
        self.banner.set_revealed(bool(self._unfinished))

    def _on_recover(self, *_):
        dirs = list(self._unfinished)
        self.banner.set_revealed(False)

        def work():
            for d in dirs:
                try:
                    out = engine.recover(d)
                    GLib.idle_add(self.toast, f"Recovered {out.name}" if out else "Nothing to recover")
                except Exception as e:  # noqa: BLE001
                    GLib.idle_add(self.toast, f"Recovery failed: {e}")
            GLib.idle_add(self._refresh_recent)
            GLib.idle_add(self._check_unfinished)
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ helpers
    def toast(self, text: str, open_path: str | None = None):
        t = Adw.Toast(title=GLib.markup_escape_text(text), timeout=4)
        if open_path:
            t.set_button_label("Open")
            t.connect("button-clicked", lambda *_: Gtk.FileLauncher.new(
                Gio.File.new_for_path(open_path)).launch(self, None, None, None))
        self.toasts.add_toast(t)
        return False

    def on_engine_event(self, kind: str, msg: str):
        if kind == "saved":
            p = Path(msg)
            extra = engine.audio_files_for(p)
            self.toast(f"Saved {p.name}" + (f" + {len(extra)} .mp3 voice file{'s' if len(extra) > 1 else ''}"
                                            if extra else ""), msg)
            self._refresh_recent()
            self.app.notify("Recording saved", p.name)
        elif kind in ("error", "live-error"):
            self.toast(msg)
            if not self.is_active():
                self.app.notify("Game Recorder", msg)
        else:
            self.toast(msg)
        return False

    def _on_close(self, *_):
        if not (self.eng.recording or self.eng.live_url or self.eng.finalizing):
            return False
        dlg = Adw.AlertDialog(heading="Stop and quit?",
                              body="The recording will be stopped and saved, and any live "
                                   "stream ended.")
        dlg.add_response("cancel", "Keep recording")
        dlg.add_response("quit", "Stop and quit")
        dlg.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")

        def resp(_d, r):
            if r != "quit":
                return
            if self.eng.live_url:
                self.eng.stop_live()
            if self.eng.recording:
                self.eng.stop_recording()
            self.toast("Saving…")

            def wait():
                if self.eng.finalizing:
                    return True
                self.app.quit()
                return False
            GLib.timeout_add(300, wait)
        dlg.connect("response", resp)
        dlg.present(self)
        return True


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.settings = config.Settings.load()
        self.engine = engine.Engine(self._engine_event)
        self.win: Window | None = None
        acts = {
            "record-toggle": (lambda: self.win.record_toggle(), ["<Control>r"]),
            "pause-toggle": (lambda: self.win.pause_toggle(), ["<Control>p"]),
            "marker": (lambda: self.win.marker(), ["<Control>m"]),
            "screenshot": (lambda: self.win.screenshot(), ["<Control><Shift>s"]),
            "live-toggle": (lambda: self.win.live_toggle(), ["<Control>l"]),
            "start-elgato": (lambda: self.win.start_elgato(), []),
            "settings": (lambda: self.win.prefs.present(self.win), ["<Control>comma"]),
            "open-folder": (self._open_folder, []),
            "shortcuts": (self._shortcuts, []),
            "about": (self._about, []),
            "quit": (lambda: self.win.close() if self.win else self.quit(), ["<Control>q"]),
        }
        for name, (fn, accels) in acts.items():
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, f=fn: f())
            self.add_action(a)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # Ctrl+C in a terminal / logout: quit cleanly so a recording is saved
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self._on_signal)

    def _on_signal(self):
        self.quit()             # do_shutdown stops the capture and saves
        return GLib.SOURCE_REMOVE

    def do_activate(self):
        if not self.win:
            self.win = Window(self)
        self.win.present()

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        unknown = [a for a in args if a not in CLI_ACTIONS]
        if unknown:
            cmdline.printerr_literal("Unknown option(s): " + " ".join(unknown) +
                                     "\nOptions: " + " ".join(CLI_ACTIONS) + "\n")
            return 2
        if not self.win:
            self.win = Window(self)
        if not args:
            self.win.present()
        for a in args:
            self.activate_action(CLI_ACTIONS[a], None)
        return 0

    def do_shutdown(self):
        self.engine.shutdown()
        Adw.Application.do_shutdown(self)

    def _engine_event(self, kind, msg):
        if self.win:
            GLib.idle_add(self.win.on_engine_event, kind, msg)

    def notify(self, title: str, body: str):
        n = Gio.Notification.new(title)
        n.set_body(body)
        self.send_notification(None, n)

    def _open_folder(self):
        folder = Path(self.settings.folder)
        folder.mkdir(parents=True, exist_ok=True)
        Gtk.FileLauncher.new(Gio.File.new_for_path(str(folder))).launch(self.win, None, None, None)

    def _shortcuts(self):
        here = Path(__file__).resolve().parent.parent / "game-recorder"
        body = ("In this window:\n"
                "  Ctrl+R  record / stop\n  Ctrl+P  pause / resume\n  Ctrl+M  marker\n"
                "  Ctrl+Shift+S  screenshot\n  Ctrl+L  go live / end stream\n\n"
                "From anywhere (even while the window is hidden): add them in GNOME "
                "Settings → Keyboard → Custom Shortcuts with these commands:\n"
                f"  {here} --toggle-record\n  {here} --toggle-pause\n  {here} --marker\n"
                f"  {here} --screenshot\n  {here} --toggle-live")
        dlg = Adw.AlertDialog(heading="Keyboard shortcuts", body=body)
        dlg.set_body_use_markup(False)
        dlg.add_response("ok", "OK")
        dlg.present(self.win)

    def _about(self):
        Adw.AboutDialog(application_name="Game Recorder", application_icon=APP_ID,
                        developer_name="Mario", version="0.1",
                        comments="Record and stream from an Elgato HD60 S on Linux.",
                        license_type=Gtk.License.MIT_X11,
                        website="https://mnavas.github.io/game-recorder/",
                        issue_url="https://github.com/mnavas/game-recorder/issues").present(self.win)


def main() -> int:
    return App().run(sys.argv)
