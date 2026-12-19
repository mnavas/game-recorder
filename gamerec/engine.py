"""Recording / streaming engine built on ffmpeg.

One "capture" ffmpeg process reads the card and writes, depending on what is
active:
  * the recording   -> a part file (.mkv) inside a hidden parts folder
  * the live stream -> MPEG-TS over UDP to 127.0.0.1, picked up by a separate
                       "relay" ffmpeg that pushes it to Twitch/YouTube. If the
                       network or the stream key fails, only the relay dies:
                       the recording never stops because of the stream.
  * a 1 fps still   -> latest.png, used for instant screenshots

ffmpeg can't pause, so Pause ends the current part and Resume starts a new
one. Stop joins the parts losslessly (no re-encode) and adds the markers as
chapters. Starting/stopping the stream also restarts the capture process,
which leaves a ~1 s gap in the recording at that moment.

The parts folder keeps a manifest, so a recording interrupted by a crash or
power cut can be recovered (see find_unfinished / recover).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import device

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "game-recorder"
LOGS = Path.home() / ".cache" / "game-recorder"
PARTS_PREFIX = ".gamerec-parts-"

QUALITIES = {                 # label: (x264 preset, crf, approx GB per hour)
    "high": ("veryfast", 18, 9),
    "standard": ("veryfast", 20, 6),
    "light": ("superfast", 22, 5),
}

STREAM_QUALITIES = {          # label: (width, height, fps, video kbit/s)
    "720p60": (1280, 720, 60, 4500),
    "1080p30": (1920, 1080, 30, 6000),
    "1080p60": (1920, 1080, 60, 6000),
}


def safe_name(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in " -_.()" else "_" for c in name.strip())
    return keep.strip(" .")[:80]


def hms(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


@dataclass
class Session:
    folder: Path
    final: Path
    parts_dir: Path
    quality: str
    mic: str | None
    parts: list[Path] = field(default_factory=list)
    durations: list[float] = field(default_factory=list)   # finished parts
    markers: list[float] = field(default_factory=list)
    desktop: str | None = None      # computer sound (Discord, calls…), own track
    split_audio: bool = False       # mic / computer sound as .mp3 files next to the video

    def manifest(self) -> dict:
        return {"final": str(self.final), "quality": self.quality, "mic": self.mic, "desktop": self.desktop,
                "split_audio": self.split_audio,
                "parts": [p.name for p in self.parts], "durations": self.durations,
                "markers": self.markers}

    def save_manifest(self) -> None:
        tmp = self.parts_dir / "manifest.json.tmp"
        tmp.write_text(json.dumps(self.manifest(), indent=1))
        tmp.replace(self.parts_dir / "manifest.json")


class Engine:
    def __init__(self, on_event: Callable[[str, str], None] | None = None):
        # on_event(kind, message) is called from worker threads.
        # kinds: info, saved, error, live, live-error
        self.on_event = on_event or (lambda k, m: None)
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._proc_has_rec = False
        self._relay: subprocess.Popen | None = None
        self._relay_gen = 0
        self._stopping = False
        self.session: Session | None = None
        self.paused = False
        self.live_url: str | None = None
        self.stream_quality = "720p60"
        self.live_since: float | None = None
        self.live_state = "off"           # off / connecting / live / retrying
        self.finalizing = False
        # progress of the running capture process
        self._out_time = 0.0
        self._frames = 0
        self._fps = 0.0
        self._fps_window: list[tuple[float, int]] = []
        self._started_at = 0.0
        self._port = 0
        self._rate = 60.0                 # input frame rate, for frames -> seconds
        self.game_audio: str | None = None
        self.mic: str | None = None           # mic for streaming when not recording
        self.desktop: str | None = None       # computer sound, likewise
        self._fails = 0
        self.video_dev: str | None = None
        RUNTIME.mkdir(parents=True, exist_ok=True)
        LOGS.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ state
    @property
    def recording(self) -> bool:
        return self.session is not None

    @property
    def busy(self) -> bool:
        """The card is in use by us."""
        return self._proc is not None and self._proc.poll() is None

    def rec_seconds(self) -> float:
        with self._lock:
            if not self.session:
                return 0.0
            done = sum(self.session.durations)
            if self._proc_has_rec and self.busy:
                done += self._part_time()
            return done

    def _part_time(self) -> float:
        # ffmpeg's out_time trails by up to ~1 s with several outputs; the
        # frame counter of the recording output is exact.
        return self._frames / self._rate if self._frames else self._out_time

    def rec_bytes(self) -> int:
        s = self.session
        if not s:
            return 0
        total = 0
        for p in s.parts:
            try:
                total += p.stat().st_size
            except OSError:
                pass
        return total

    def fps(self) -> float:
        return self._fps if self.busy else 0.0

    def live_seconds(self) -> float:
        return time.monotonic() - self.live_since if self.live_since else 0.0

    # ------------------------------------------------------------- recording
    def start_recording(self, folder: str | Path, name: str, quality: str = "standard",
                        mic: str | None = None, desktop: str | None = None,
                        split_audio: bool = False) -> Path:
        with self._lock:
            if self.session or self.finalizing:
                raise RuntimeError("Already recording")
            folder = Path(folder).expanduser()
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            nm = safe_name(name)
            final = folder / f"{stamp}{'_' + nm if nm else ''}.mkv"
            n = 2
            while final.exists():
                final = folder / f"{stamp}{'_' + nm if nm else ''}_{n}.mkv"
                n += 1
            parts_dir = folder / f"{PARTS_PREFIX}{stamp}"
            parts_dir.mkdir()
            self.session = Session(folder, final, parts_dir, quality, mic, desktop=desktop,
                                   split_audio=split_audio)
            self.session.save_manifest()
            self.paused = False
            try:
                self._restart()
            except Exception:
                shutil.rmtree(parts_dir, ignore_errors=True)
                self.session = None
                raise
            return final

    def pause(self) -> None:
        with self._lock:
            if self.session and not self.paused:
                self.paused = True
                self._restart()

    def resume(self) -> None:
        with self._lock:
            if self.session and self.paused:
                self.paused = False
                self._restart()

    def add_marker(self) -> float | None:
        with self._lock:
            if not self.session:
                return None
            t = round(self.rec_seconds(), 3)
            self.session.markers.append(t)
            self.session.save_manifest()
            return t

    def stop_recording(self) -> None:
        """Stops capture and joins the parts in the background ('saved' event)."""
        with self._lock:
            if not self.session:
                return
            sess = self.session
            self._stop_proc()             # records the last part's length
            self.session = None
            self.paused = False
            self.finalizing = True
            self._restart()               # keeps streaming if live
        threading.Thread(target=self._finalize_thread, args=(sess,), daemon=True).start()

    def _finalize_thread(self, sess: Session) -> None:
        try:
            out = finalize(sess)
            if out:
                self.on_event("saved", str(out))
            else:
                self.on_event("info", "Nothing was recorded")
        except Exception as e:  # noqa: BLE001
            self.on_event("error", f"Could not save the recording: {e}. "
                                   f"The pieces are kept in {sess.parts_dir}")
        finally:
            self.finalizing = False

    # ----------------------------------------------------------------- stream
    def go_live(self, url: str, quality: str = "720p60") -> None:
        with self._lock:
            self.live_url = url
            self.stream_quality = quality
            self.live_state = "connecting"
            self.live_since = time.monotonic()
            self._restart()

    def stop_live(self) -> None:
        with self._lock:
            if not self.live_url:
                return
            self.live_url = None
            self.live_since = None
            self.live_state = "off"
            self._stop_relay()
            self._restart()

    # ------------------------------------------------------------- screenshot
    def screenshot(self, folder: str | Path, name: str = "") -> Path:
        folder = Path(folder).expanduser() / "Screenshots"
        folder.mkdir(parents=True, exist_ok=True)
        nm = safe_name(name)
        out = folder / f"{datetime.now():%Y-%m-%d_%H-%M-%S}{'_' + nm if nm else ''}.png"
        latest = RUNTIME / "latest.png"
        if self.busy and latest.exists() and time.time() - latest.stat().st_mtime < 3:
            shutil.copyfile(latest, out)
            return out
        if self.busy:
            raise RuntimeError("No picture yet — try again in a second")
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
               *self._video_input(), "-frames:v", "1", str(out)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if p.returncode != 0 or not out.exists():
            raise RuntimeError(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "no picture")
        return out

    # ---------------------------------------------------------------- process
    def _video_input(self) -> list[str]:
        if device.FAKE:
            return ["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60,realtime"]
        dev = device.find_video_dev()
        if not dev:
            raise RuntimeError("The HD60 S isn't available (start the Elgato first)")
        self.video_dev = dev
        try:
            sig = device.query_signal(dev)
            if sig and sig.fps > 1:
                self._rate = sig.fps
        except device.Busy:
            pass
        return ["-thread_queue_size", "1024", "-f", "v4l2", "-input_format", "yuyv422", "-i", dev]

    @staticmethod
    def _audio_input(src: str, fake_freq: int) -> list[str]:
        if device.FAKE and not src.startswith("alsa_"):
            return ["-f", "lavfi", "-i", f"sine=frequency={fake_freq}:sample_rate=48000,arealtime"]
        return ["-thread_queue_size", "1024", "-f", "pulse", "-i", src]

    def _build_cmd(self, rec: bool, live: bool) -> tuple[list[str], Path | None]:
        game = self.game_audio or device.game_audio_source()
        if not game and device.FAKE:
            game = "fake-game-audio"
        mic = self.session.mic if self.session else self.mic
        desktop = self.session.desktop if self.session else self.desktop
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "warning",
               "-progress", "pipe:1", "-nostats", "-y"]
        cmd += self._video_input()
        a_game = a_mic = a_desk = None
        idx = 1
        if game:
            cmd += self._audio_input(game, 440)
            a_game, idx = idx, idx + 1
        if mic:
            cmd += self._audio_input(mic, 880)
            a_mic, idx = idx, idx + 1
        if desktop:
            cmd += self._audio_input(desktop, 660)
            a_desk, idx = idx, idx + 1
        audio = [a for a in (a_game, a_mic, a_desk) if a is not None]

        vouts = (["rec"] if rec else []) + ["snap"] + (["live"] if live else [])
        fc = [f"[0:v]format=yuv420p,split={len(vouts)}" + "".join(f"[v{n}]" for n in vouts)]
        fc.append("[vsnap]fps=1,format=rgb24[vsnapo]")
        sw, sh, sfps, skbps = STREAM_QUALITIES[self.stream_quality]
        if live:
            fc.append(f"[vlive]scale={sw}:{sh}:flags=bicubic,fps={sfps}[vliveo]")
            if len(audio) > 1:   # the stream gets one mix of everything
                fc.append("".join(f"[{a}:a]" for a in audio)
                          + f"amix=inputs={len(audio)}:duration=longest:normalize=0[alive]")
        cmd += ["-filter_complex", ";".join(fc)]

        part = None
        if rec:
            s = self.session
            assert s is not None
            part = s.parts_dir / f"part{len(s.parts) + 1:03d}.mkv"
            preset, crf, _ = QUALITIES.get(s.quality, QUALITIES["standard"])
            cmd += ["-map", "[vrec]"]
            if a_game is not None:
                cmd += ["-map", f"{a_game}:a"]
            if a_mic is not None:
                cmd += ["-map", f"{a_mic}:a"]
            if a_desk is not None:
                cmd += ["-map", f"{a_desk}:a"]
            cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]
            if audio:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-ac", "2", "-ar", "48000"]
            titles = [t for a, t in ((a_game, "Game"), (a_mic, "Microphone"), (a_desk, "Computer audio"))
                      if a is not None]
            for n, t in enumerate(titles):
                cmd += [f"-metadata:s:a:{n}", f"title={t}"]
            cmd += ["-f", "matroska", str(part)]

        cmd += ["-map", "[vsnapo]", "-c:v", "png", "-compression_level", "1",
                "-update", "1", "-atomic_writing", "1", "-f", "image2", str(RUNTIME / "latest.png")]

        if live:
            self._port = _free_udp_port()
            gop = sfps * 2
            cmd += ["-map", "[vliveo]"]
            if len(audio) > 1:
                cmd += ["-map", "[alive]"]
            elif audio:
                cmd += ["-map", f"{audio[0]}:a"]
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                    "-b:v", f"{skbps}k", "-maxrate", f"{skbps}k", "-bufsize", f"{skbps * 2}k",
                    "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
                    "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-ar", "48000",
                    "-f", "mpegts", f"udp://127.0.0.1:{self._port}?pkt_size=1316"]
        return cmd, part

    def _restart(self) -> None:
        """Make the running capture process match the wanted outputs."""
        with self._lock:
            self._stop_proc()
            rec = bool(self.session and not self.paused)
            live = bool(self.live_url)
            if not rec and not live:
                return
            if not device.FAKE:
                self.game_audio = device.game_audio_source()
            cmd, part = self._build_cmd(rec, live)
            if part:
                self.session.parts.append(part)
                self.session.save_manifest()
            log = open(LOGS / "capture.log", "w")
            log.write(" ".join(cmd) + "\n\n")
            log.flush()
            self._out_time = 0.0
            self._frames = 0
            self._fps = 0.0
            self._fps_window = []
            self._started_at = time.monotonic()
            self._proc_has_rec = bool(part)
            self._stopping = False
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log,
                                          stdin=subprocess.DEVNULL, text=True,
                                          start_new_session=True)
            threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()
            if live:
                self._start_relay()

    def _stop_proc(self) -> None:
        p = self._proc
        if not p:
            return
        self._stopping = True
        if p.poll() is None:
            try:
                p.send_signal(signal.SIGINT)
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        if self._proc_has_rec and self.session:
            measured = probe_duration(self.session.parts[-1])
            self.session.durations.append(round(measured or self._part_time(), 3))
            self.session.save_manifest()
        self._proc = None
        self._proc_has_rec = False

    def _reader(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            k, _, v = line.strip().partition("=")
            if k == "out_time_us":
                try:
                    t = int(v) / 1e6
                    if t >= 0:
                        self._out_time = t
                except ValueError:
                    pass
            elif k == "frame":
                try:
                    self._frames = int(v)
                except ValueError:
                    pass
            elif k == "progress":
                now = time.monotonic()
                w = self._fps_window
                w.append((now, self._frames))
                while len(w) > 2 and now - w[0][0] > 5:
                    w.pop(0)
                if len(w) >= 2 and w[-1][0] > w[0][0]:
                    self._fps = (w[-1][1] - w[0][1]) / (w[-1][0] - w[0][0])
        proc.wait()
        if proc is self._proc and not self._stopping:
            ran = time.monotonic() - self._started_at
            self._fails = 0 if ran > 15 else self._fails + 1
            if self._fails >= 3:
                self.on_event("error", "Capture keeps failing: "
                              + _log_tail(LOGS / "capture.log")
                              + ". Check the card and press Record/Resume again.")
                with self._lock:
                    if proc is self._proc:
                        self._stop_proc()
                        if self.session:
                            self.paused = True
                        self.live_url = None
                        self.live_since = None
                        self.live_state = "off"
                        self._stop_relay()
                self._fails = 0
                return
            # capture died on its own (card unplugged, signal change, ...)
            self.on_event("error", "Capture stopped unexpectedly: "
                          + _log_tail(LOGS / "capture.log") + ". Restarting…")
            time.sleep(2)
            with self._lock:
                if proc is self._proc and not self._stopping:
                    try:
                        self._restart()
                    except Exception as e:  # noqa: BLE001
                        self.on_event("error", f"Could not restart capture: {e}")

    # ------------------------------------------------------------------ relay
    def _start_relay(self) -> None:
        self._stop_relay()
        self._relay_gen += 1
        gen = self._relay_gen
        url = self.live_url
        port = self._port
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
               "-fflags", "+genpts",
               "-i", f"udp://127.0.0.1:{port}?fifo_size=100000&overrun_nonfatal=1",
               "-c", "copy", "-f", "flv", url]
        if url and url.startswith("file:"):           # used by the tests
            cmd = cmd[:-3] + ["-c", "copy", "-f", "mpegts", url[5:]]
        log = open(LOGS / "stream.log", "w")
        self._relay = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       start_new_session=True)
        threading.Thread(target=self._relay_watch, args=(self._relay, gen), daemon=True).start()

    def _stop_relay(self) -> None:
        self._relay_gen += 1
        r = self._relay
        self._relay = None
        if r and r.poll() is None:
            r.send_signal(signal.SIGINT)
            try:
                r.wait(timeout=5)
            except subprocess.TimeoutExpired:
                r.kill()
                r.wait()

    def _relay_watch(self, relay: subprocess.Popen, gen: int) -> None:
        t0 = time.monotonic()
        while relay.poll() is None:
            if gen == self._relay_gen and self.live_state == "connecting" and time.monotonic() - t0 > 4:
                self.live_state = "live"
                self.on_event("live", "You're live")
            time.sleep(0.5)
        if gen != self._relay_gen or not self.live_url:
            return                                   # stopped on purpose
        reason = _log_tail(LOGS / "stream.log")
        self.live_state = "retrying"
        self.on_event("live-error", f"Stream dropped ({reason}). Retrying in 5 s…")
        time.sleep(5)
        with self._lock:
            if gen == self._relay_gen and self.live_url:
                self.live_state = "connecting"
                self._start_relay()

    # --------------------------------------------------------------- shutdown
    def shutdown(self) -> None:
        """Stop everything; a running recording is saved (blocking)."""
        sess = None
        with self._lock:
            self.live_url = None
            self._stop_relay()
            sess = self.session
            self._stop_proc()
            self.session = None
        if sess:
            finalize(sess)


# ------------------------------------------------------------------ helpers

def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _log_tail(path: Path) -> str:
    try:
        lines = [ln.strip() for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
    except OSError:
        return "unknown error"
    lines = [ln for ln in lines if not ln.startswith("ffmpeg ")]
    return lines[-1][:200] if lines else "unknown error"


def probe_duration(path: Path) -> float:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(path)], capture_output=True, text=True,
                             timeout=60).stdout.strip()
        return float(out)
    except (ValueError, OSError, subprocess.SubprocessError):
        return 0.0


def _chapters(markers: list[float], total: float) -> str:
    pts = [0.0] + sorted(m for m in markers if 0 < m < total)
    out = [";FFMETADATA1"]
    for i, start in enumerate(pts):
        end = pts[i + 1] if i + 1 < len(pts) else total
        out += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}",
                f"END={int(end * 1000)}", f"title={'Start' if i == 0 else f'Marker {i}'}"]
    return "\n".join(out) + "\n"


def finalize(sess: Session) -> Path | None:
    """Join the parts into the final file (lossless) with markers as chapters."""
    parts = [p for p in sess.parts if p.exists() and p.stat().st_size > 1024]
    if not parts:
        shutil.rmtree(sess.parts_dir, ignore_errors=True)
        return None
    total = sum(sess.durations) if len(sess.durations) == len(sess.parts) else 0.0
    if total <= 0:
        total = sum(probe_duration(p) for p in parts)
    if len(parts) == 1 and not sess.markers:
        os.replace(parts[0], sess.final)
    else:
        lst = sess.parts_dir / "list.txt"
        lst.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in parts))
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
               "-f", "concat", "-safe", "0", "-i", str(lst)]
        if sess.markers:
            chap = sess.parts_dir / "chapters.txt"
            chap.write_text(_chapters(sess.markers, total))
            cmd += ["-i", str(chap), "-map_chapters", "1"]
        cmd += ["-map", "0", "-c", "copy", str(sess.final)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0 or not sess.final.exists():
            raise RuntimeError(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "ffmpeg failed")
    if sess.split_audio:
        split_voice_tracks(sess.final)    # failure keeps every track inside the video
    shutil.rmtree(sess.parts_dir, ignore_errors=True)
    return sess.final


def audio_files_for(video: Path) -> list[Path]:
    """The .mp3 voice files saved next to a recording, if any."""
    return [p for t in VOICE_TRACKS if (p := video.with_name(f"{video.stem} - {t}.mp3")).exists()]


VOICE_TRACKS = ("Microphone", "Computer audio")


def split_voice_tracks(video: Path) -> list[Path]:
    """Move the Microphone / Computer audio tracks out of the video into .mp3
    files beside it. They are cut from the very same recording, so every file
    starts at the video's first frame and has its length: drop them all at 0:00
    in an editor and they line up. The game sound stays in the video."""
    try:
        info = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)],
            capture_output=True, text=True, timeout=60).stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    titles = [(s.get("tags") or {}).get("title", "") for s in audio]
    voices = [(n, t) for n, t in enumerate(titles) if t in VOICE_TRACKS]
    if not voices:
        return []
    try:
        length = float((info.get("format") or {}).get("duration") or 0) or probe_duration(video)
    except ValueError:
        length = probe_duration(video)
    made: list[Path] = []
    try:
        for n, t in voices:
            out = video.with_name(f"{video.stem} - {t}.mp3")
            # first_pts=0 pads silence if the track started a hair after the video,
            # so 0:00 in the mp3 is 0:00 in the video; async fills any gap at a
            # pause; apad + -t make it end exactly where the video ends.
            cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(video),
                   "-map", f"0:a:{n}", "-af", "aresample=async=1:first_pts=0,apad",
                   *(["-t", f"{length:.3f}"] if length > 0 else []),
                   "-c:a", "libmp3lame", "-q:a", "2", "-metadata", f"title={video.stem} ({t})",
                   str(out)]
            p = subprocess.run(cmd, capture_output=True, text=True)
            if p.returncode != 0 or not out.exists():
                raise RuntimeError(p.stderr.strip()[-200:] or "ffmpeg failed")
            made.append(out)
        keep = [n for n, t in enumerate(titles) if t not in VOICE_TRACKS]
        tmp = video.with_name(video.stem + ".tmp.mkv")
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(video),
               "-map", "0:v", *sum((["-map", f"0:a:{n}"] for n in keep), []),
               "-map_chapters", "0", "-c", "copy", str(tmp)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise RuntimeError(p.stderr.strip()[-200:] or "ffmpeg failed")
        os.replace(tmp, video)
        return made
    except Exception:  # noqa: BLE001
        for f in made:
            f.unlink(missing_ok=True)
        return []


def find_unfinished(folder: str | Path) -> list[Path]:
    """Parts folders left behind by a crash."""
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        return []
    return sorted(d for d in folder.glob(PARTS_PREFIX + "*") if (d / "manifest.json").exists())


def recover(parts_dir: Path) -> Path | None:
    m = json.loads((parts_dir / "manifest.json").read_text())
    sess = Session(parts_dir.parent, Path(m["final"]), parts_dir, m.get("quality", "standard"),
                   m.get("mic"), [parts_dir / n for n in m["parts"]],
                   m.get("durations", []), m.get("markers", []), m.get("desktop"),
                   m.get("split_audio", False))
    if sess.final.exists():
        sess.final = sess.final.with_name(sess.final.stem + "_recovered.mkv")
    return finalize(sess)
