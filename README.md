# game-recorder

Record (and stream) gaming sessions from an **Elgato Game Capture HD60 S** on
Ubuntu: a small remote-control app on top of ffmpeg. No OBS.

**Website:** https://mnavas.github.io/game-recorder/

<p align="center"><img src="assets/screenshots/recording-live.png" width="360"
alt="Game Recorder recording and streaming"></p>

The HD60 S has no official Linux support. It works here through
[dougg3/hd60s-linux-driver](https://github.com/dougg3/hd60s-linux-driver), a
reverse-engineered kernel driver, built locally and signed with our own key so
it loads with **Secure Boot on**.

## Install

```bash
sudo apt install ffmpeg build-essential linux-headers-$(uname -r) \
                 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-secret-1
git clone https://github.com/mnavas/game-recorder.git && cd game-recorder
git clone https://github.com/dougg3/hd60s-linux-driver drivers/hd60s-linux-driver
make -C drivers/hd60s-linux-driver
./secureboot-sign.sh      # Secure Boot on: creates/enrolls your key, then reboot once
./install-desktop.sh      # adds "Game Recorder" to the app grid
```

With Secure Boot off, skip `secureboot-sign.sh`.

## The app (remote control)

Open **Game Recorder** from the app grid (or run `./game-recorder`).

| Control | What it does |
|---|---|
| **Start Elgato** | Loads the driver after a reboot (asks for your password) |
| **Record / Stop** | Ctrl+R. Saves to `<folder>/<date>_<name>.mkv` |
| **Pause / Resume** | Ctrl+P. The paused time is left out of the file |
| **Marker** | Ctrl+M. Becomes a chapter: VLC → Playback → Chapter |
| **Screenshot** | Ctrl+Shift+S. PNG in `<folder>/Screenshots/` |
| **Go Live** | Ctrl+L. Streams to Twitch / YouTube / any RTMP server, with or without recording |
| ⚙ **Settings** | Ctrl+,. Folder, quality, microphone, computer sound, stream platform/key/quality |

- **Name** for the next recording is on the main window; it's added to the file name.
- **Microphone commentary** goes in as a separate audio track (mixed in for the stream).
- **Computer sound** (optional, under the microphone in Settings) records what this PC plays —
  friends on Discord or a call, music — as a third track, *Computer audio*. *Default output*
  follows whatever speakers or headphones are in use; you can also pick one. The stream gets one
  mix of game, mic and computer sound. If the game's own sound also plays through this PC, you'd
  hear it twice — leave the switch off then, or pick an output the game doesn't use.
- **Save voices as separate .mp3 files** (shown once the mic or computer sound is on): when the
  recording is saved, the mic and computer sound come out of the video into their own files next
  to it, e.g. `2026-12-19_20-00-00_zelda - Microphone.mp3` and `… - Computer audio.mp3`. The video
  keeps the game sound. All the files start at the video's first frame and end at its last
  frame, pauses included, so in a video editor you drop them all at 0:00 and they line up. With
  the switch off, they stay as extra tracks inside the video. If splitting ever fails, the video
  keeps every track.
- The **stream key** is stored in the GNOME keyring, not in a file.
- If the stream drops, it retries every 5 s; the recording is never affected.
- If the app is killed or the laptop crashes mid-recording, the next start offers
  **Recover** (a banner at the top).
- Hotkeys from anywhere, even while gaming with the window hidden: GNOME Settings
  → Keyboard → Custom Shortcuts, command e.g.
  `~/Code/game-recorder/game-recorder --toggle-record`
  (also `--toggle-pause`, `--marker`, `--screenshot`, `--toggle-live`).

Install / remove the launcher: `./install-desktop.sh` / `./install-desktop.sh --remove`.

## Command line (no window)

```bash
./load-driver.sh            # once after every reboot (asks for sudo)
./record.sh                 # record until Ctrl+C
./record.sh -n zelda        # -> recordings/2026-12-11_20-15-00_zelda.mkv
./record.sh -t 02:00:00     # stop by itself after 2 hours
./preview.sh                # look at the picture without recording
```

Recordings are H.264 + AAC `.mkv` at whatever the console sends (tested:
1920×1080 @ 60 fps with HDMI audio). Size depends on how busy the picture is:
measured ~6 GB/h on Standard for real gameplay (≈10 GB/h in busy scenes).

## Checklist when there's no picture

| Symptom | Cause / fix |
|---|---|
| "driver isn't loaded" | `./load-driver.sh` (needed after each reboot) |
| Warning "USB 2 link", ffmpeg sits at no `frame=` | Use a **USB 3** cable (the HD60 S's own) in a USB 3 port. USB 2 can't carry the video. |
| ffmpeg sits at no `frame=`, USB 3 OK | No HDMI signal: console off / asleep, or cable in **HDMI OUT** instead of **HDMI IN** |
| Black picture from a PlayStation | HDCP. Turn it off in the console's settings; no driver bypasses it |
| "Device or resource busy" | Another program (preview, OBS, a second record) is using the card |
| Picture stops after the console changes resolution | Stop and start the recording again |

`./detect.sh` shows all video devices, formats and audio sources.

## After a kernel update

The driver is built for one kernel version. After Ubuntu installs a new kernel
and you reboot, `load-driver.sh` will fail; rebuild and re-sign (no reboot
needed, the key is already enrolled):

```bash
cd drivers/hd60s-linux-driver && make clean && make && cd ../..
./secureboot-sign.sh
./load-driver.sh
```

(If `drivers/` is missing: `git clone https://github.com/dougg3/hd60s-linux-driver drivers/hd60s-linux-driver` first.)

## Files

| File | What it does |
|---|---|
| `game-recorder` | Starts the app (`gamerec/`: `app.py` window, `engine.py` ffmpeg, `device.py` card status, `config.py` settings) |
| `install-desktop.sh` | Adds the app to the GNOME app grid |
| `record.sh` | Command-line recorder |
| `preview.sh` | Live window via ffplay |
| `load-driver.sh` | Loads the signed driver |
| `secureboot-sign.sh` | One-time MOK key creation/enrollment + signs the driver |
| `detect.sh` | Lists capture devices, formats and audio sources |

## Tests

```bash
python3 tests/test_engine_fake.py      # engine end to end, simulated card
python3 tests/ui_walkthrough.py OUT    # clicks through the window, PNG snapshots in OUT
```
`GAMEREC_FAKE=1 ./game-recorder` runs the app with a test picture instead of the card.

## Notes

- Hardware: Inspiron 15 3520 (i5-1135G7), Ubuntu kernel 7.0, HD60 S USB ID
  `0fd9:0074` (revision 3, MStar front end), driver MCU firmware 2017-03-17.
- Encoding is software x264 `veryfast`: ~1 CPU core of 8 at 1080p60.
  Hardware encoding (Intel VA-API) would need `intel-media-va-driver`, not
  installed.
- Signing key: `/var/lib/shim-signed/mok/MOK.{priv,der}` (root-only private key).

## License

MIT, see [LICENSE](LICENSE). The HD60 S driver is a separate project
([dougg3/hd60s-linux-driver](https://github.com/dougg3/hd60s-linux-driver), GPL-2.0)
and is not included in this repository.
