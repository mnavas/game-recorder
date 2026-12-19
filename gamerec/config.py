"""Settings in ~/.config/game-recorder/settings.json; the stream key lives in
the GNOME keyring (never in the settings file)."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import gi

gi.require_version("Secret", "1")
from gi.repository import Secret  # noqa: E402

PATH = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "game-recorder" / "settings.json"
DEFAULT_FOLDER = str(Path(__file__).resolve().parent.parent / "recordings")

PLATFORMS = {                      # label: ingest URL (key appended)
    "Twitch": "rtmp://live.twitch.tv/app/",
    "YouTube": "rtmp://a.rtmp.youtube.com/live2/",
    "Custom (RTMP)": "",
}

_SCHEMA = Secret.Schema.new("io.github.mnavas.GameRecorder", Secret.SchemaFlags.NONE,
                            {"platform": Secret.SchemaAttributeType.STRING})


@dataclass
class Settings:
    folder: str = DEFAULT_FOLDER
    name: str = ""
    quality: str = "standard"
    mic_enabled: bool = False
    mic_source: str = ""
    desktop_enabled: bool = False
    desktop_source: str = ""        # "" = whatever output is the default right now
    split_audio: bool = False       # voices as .mp3 files next to the video (for editing)
    platform: str = "Twitch"
    custom_url: str = ""
    stream_quality: str = "720p60"

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(PATH.read_text())
        except (OSError, json.JSONDecodeError):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def save(self) -> None:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2))
        tmp.replace(PATH)

    def stream_url(self, key: str) -> str:
        base = PLATFORMS.get(self.platform, "") or self.custom_url.strip()
        if not base:
            return ""
        if key and not base.endswith("/"):
            base += "/"
        return base + key.strip()


def get_stream_key(platform: str) -> str:
    try:
        return Secret.password_lookup_sync(_SCHEMA, {"platform": platform}, None) or ""
    except Exception:  # noqa: BLE001  (keyring locked/unavailable)
        return ""


def set_stream_key(platform: str, key: str) -> None:
    if key:
        Secret.password_store_sync(_SCHEMA, {"platform": platform}, Secret.COLLECTION_DEFAULT,
                                   f"Game Recorder stream key ({platform})", key, None)
    else:
        Secret.password_clear_sync(_SCHEMA, {"platform": platform}, None)
