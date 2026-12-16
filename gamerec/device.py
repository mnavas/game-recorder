"""Elgato HD60 S detection: driver, USB link, HDMI signal, audio sources.

Everything here is read-only except load_driver(), which asks for the admin
password (pkexec) and runs load-driver.sh.

GAMEREC_FAKE=1 in the environment simulates a connected card with a test
picture, so the app can be tried without the hardware.
"""
from __future__ import annotations

import errno
import fcntl
import glob
import json
import os
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
FAKE = os.environ.get("GAMEREC_FAKE") == "1"

CARD_NAME = "HD60 S"                      # V4L2 device name the driver uses
USB_PRODUCT = "Game Capture HD60 S"       # USB product string
AUDIO_PREFIX = "alsa_input.usb-Elgato"    # PipeWire node name of its HDMI audio


@dataclass
class Signal:
    width: int
    height: int
    interlaced: bool
    fps: float

    def __str__(self) -> str:
        return f"{self.width}×{self.height}{'i' if self.interlaced else 'p'} · {self.fps:.0f} fps"


@dataclass
class DeviceStatus:
    driver_loaded: bool = False
    usb_present: bool = False
    usb_speed: int | None = None          # Mbit/s: 480 = USB 2, 5000 = USB 3
    video_dev: str | None = None
    signal: Signal | None = None
    signal_busy: bool = False             # card in use: signal not re-queried
    game_audio: str | None = None

    @property
    def usb3(self) -> bool:
        return (self.usb_speed or 0) >= 5000

    @property
    def ready(self) -> bool:
        return bool(self.driver_loaded and self.video_dev and self.usb3
                    and (self.signal or self.signal_busy))

    def summary(self) -> tuple[str, str, str]:
        """(level, title, detail) — level is ok / warn / error."""
        if not self.usb_present:
            return "error", "Not connected", "Plug the HD60 S into a USB 3 port"
        if not self.driver_loaded:
            return "warn", "Driver not started", "Press “Start Elgato” (asks for your password)"
        if not self.usb3:
            return ("error", "Slow USB connection",
                    f"Connected at {self.usb_speed} Mbit/s (USB 2): no video gets through. "
                    "Use the HD60 S’s own USB 3 cable.")
        if not self.video_dev:
            return "warn", "Starting…", "Waiting for the capture device to appear"
        if self.signal_busy:
            return "ok", "Ready", "In use"
        if not self.signal:
            return "warn", "No HDMI signal", "Is the console on, and plugged into HDMI IN?"
        return "ok", "Ready", str(self.signal)


# --- sysfs ------------------------------------------------------------------

def _read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def find_video_dev() -> str | None:
    for d in sorted(glob.glob("/sys/class/video4linux/video*")):
        if CARD_NAME in _read(f"{d}/name"):
            return "/dev/" + os.path.basename(d)
    return None


def usb_link() -> int | None:
    """Link speed of the HD60 S in Mbit/s, or None if it isn't plugged in."""
    for d in glob.glob("/sys/bus/usb/devices/*"):
        if _read(f"{d}/product") == USB_PRODUCT:
            try:
                return int(_read(f"{d}/speed"))
            except ValueError:
                return 0
    return None


# --- HDMI signal via VIDIOC_QUERY_DV_TIMINGS ------------------------------------

_DV_SIZE = 132                                           # sizeof(struct v4l2_dv_timings)
_QUERY_DV = (2 << 30) | (_DV_SIZE << 16) | (ord("V") << 8) | 99


class Busy(Exception):
    pass


def query_signal(dev: str) -> Signal | None:
    """Current HDMI input, None when there's no signal. Raises Busy if the
    device can't be opened right now."""
    try:
        fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
    except OSError as e:
        raise Busy(str(e)) from e
    try:
        buf = bytearray(_DV_SIZE)
        try:
            fcntl.ioctl(fd, _QUERY_DV, buf)
        except OSError as e:
            if e.errno in (errno.ENOLINK, errno.ENOLCK, errno.ERANGE):
                return None
            raise Busy(str(e)) from e
        # struct v4l2_bt_timings after the u32 type field (packed)
        w, h, inter, _pol, pclk = struct.unpack_from("<IIIIQ", buf, 4)
        hfp, hs, hbp, vfp, vs, vbp = struct.unpack_from("<6I", buf, 4 + 24)
        total = (w + hfp + hs + hbp) * (h + vfp + vs + vbp)
        if not w or not h:
            return None
        fps = pclk / total if total else 0.0
        if inter:
            fps *= 2
        return Signal(w, h, bool(inter), fps)
    finally:
        os.close(fd)


# --- audio (PipeWire) -----------------------------------------------------------

@dataclass
class AudioSource:
    name: str          # node.name, usable as an ffmpeg pulse input
    label: str


def audio_sources() -> list[AudioSource]:
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout
        objs = json.loads(out or "[]")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []
    found = []
    for o in objs:
        props = (o.get("info") or {}).get("props") or {}
        if o.get("type") == "PipeWire:Interface:Node" and props.get("media.class") == "Audio/Source":
            name = props.get("node.name")
            if name:
                found.append(AudioSource(name, props.get("node.description") or props.get("node.nick") or name))
    return found


def game_audio_source(sources: list[AudioSource] | None = None) -> str | None:
    for s in sources if sources is not None else audio_sources():
        if s.name.startswith(AUDIO_PREFIX):
            return s.name
    return None


# Records whatever the default output (speakers / headphones) is playing, and
# follows it when you switch outputs. Understood by ffmpeg's pulse input on
# both PulseAudio and PipeWire.
DEFAULT_MONITOR = "@DEFAULT_MONITOR@"


def speaker_outputs() -> list[AudioSource]:
    """Each output (speakers, headphones, HDMI…) as a recordable "monitor" —
    what the computer is playing on it: game chat, Discord, calls, music."""
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout
        objs = json.loads(out or "[]")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []
    found = []
    for o in objs:
        props = (o.get("info") or {}).get("props") or {}
        if o.get("type") == "PipeWire:Interface:Node" and props.get("media.class") == "Audio/Sink":
            name = props.get("node.name")
            if name:
                found.append(AudioSource(name + ".monitor",
                                         props.get("node.description") or props.get("node.nick") or name))
    return found


def microphones(sources: list[AudioSource] | None = None) -> list[AudioSource]:
    """Audio inputs that aren't the capture card (mics, headsets)."""
    return [s for s in (sources if sources is not None else audio_sources())
            if not s.name.startswith(AUDIO_PREFIX)]


# --- status / driver --------------------------------------------------------------

def status(check_audio: bool = True, in_use: bool = False) -> DeviceStatus:
    if FAKE:
        return DeviceStatus(True, True, 5000, "/dev/fake", Signal(1920, 1080, False, 60.0),
                            in_use, "fake-game-audio")
    st = DeviceStatus()
    st.driver_loaded = os.path.isdir("/sys/module/hd60s")
    st.usb_speed = usb_link()
    st.usb_present = st.usb_speed is not None
    st.video_dev = find_video_dev() if st.driver_loaded else None
    if st.video_dev:
        if in_use:
            st.signal_busy = True
        else:
            try:
                st.signal = query_signal(st.video_dev)
            except Busy:
                st.signal_busy = True
    if check_audio and st.video_dev:
        st.game_audio = game_audio_source()
    return st


def load_driver() -> tuple[bool, str]:
    """Load the signed driver; shows the system password dialog."""
    if FAKE:
        return True, "fake"
    script = PROJECT / "load-driver.sh"
    try:
        p = subprocess.run(["pkexec", "/bin/bash", str(script)],
                           capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    if p.returncode == 126:
        return False, "Cancelled"
    return p.returncode == 0, (p.stdout + p.stderr).strip()
