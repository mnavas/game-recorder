"""End-to-end engine test with a simulated card (no hardware needed).

    python3 tests/test_engine_fake.py

Records 1080p60 test video + test tones, exercising pause/resume, markers,
screenshots, streaming (to a local file instead of Twitch) and the final join.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["GAMEREC_FAKE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gamerec import engine  # noqa: E402

events = []
eng = engine.Engine(lambda k, m: (events.append((k, m)), print(f"  event {k}: {m}")))
tmp = Path(tempfile.mkdtemp(prefix="gamerec-test-"))
stream_out = tmp / "stream.ts"


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                          "-show_streams", "-show_chapters", str(path)],
                         capture_output=True, text=True).stdout
    return json.loads(out)


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        global failed
        failed = True


failed = False
print("record 4 s")
final = eng.start_recording(tmp, "test run", "light")
time.sleep(4)
check(eng.fps() > 50, f"capturing at {eng.fps():.1f} fps")
m1 = eng.add_marker()
check(m1 is not None and 2.5 < m1 < 4.5, f"marker 1 at {m1}")
time.sleep(1.5)                       # let latest.png be written
shot = eng.screenshot(tmp, "test")
check(shot.exists() and shot.stat().st_size > 10000, f"screenshot while recording ({shot.name})")

print("pause 2 s")
eng.pause()
t_paused = eng.rec_seconds()
time.sleep(2)
check(abs(eng.rec_seconds() - t_paused) < 0.01, f"timer frozen while paused ({t_paused:.1f} s)")
shot2 = eng.screenshot(tmp)
check(shot2.exists(), "screenshot while idle (opens the card directly)")

print("resume + go live 6 s")
eng.resume()
eng.go_live("file:" + str(stream_out), "720p60")
time.sleep(6)
check(eng.live_state == "live", f"live state = {eng.live_state}")
m2 = eng.add_marker()
eng.stop_live()
time.sleep(2)
print("stop")
total_expected = eng.rec_seconds()
eng.stop_recording()
for _ in range(60):
    if not eng.finalizing:
        break
    time.sleep(0.5)

check(final.exists(), f"final file {final.name}")
check(not any(tmp.glob(engine.PARTS_PREFIX + "*")), "parts folder removed")
info = probe(final)
dur = float(info["format"]["duration"])
check(abs(dur - total_expected) < 1.5, f"duration {dur:.1f} s ≈ timer {total_expected:.1f} s")
v = [s for s in info["streams"] if s["codec_type"] == "video"][0]
check((v["width"], v["height"]) == (1920, 1080) and v["avg_frame_rate"] in ("60/1", "0/0"),
      f"video {v['width']}x{v['height']} {v['avg_frame_rate']}")
check(sum(s["codec_type"] == "audio" for s in info["streams"]) == 1, "one audio track (game)")
chap = [c["tags"]["title"] for c in info.get("chapters", [])]
check(chap == ["Start", "Marker 1", "Marker 2"], f"chapters {chap}")
check(stream_out.exists() and stream_out.stat().st_size > 100000,
      f"stream output {stream_out.stat().st_size if stream_out.exists() else 0} bytes")
sinfo = probe(stream_out)
sv = [s for s in sinfo["streams"] if s["codec_type"] == "video"]
check(bool(sv) and sv[0]["height"] == 720, "stream is 720p")
check(not any(k == "error" for k, _ in events), "no error events")

print("record with mic + computer sound, through a pause and while live")
stream2 = tmp / "stream2.ts"
final2 = eng.start_recording(tmp, "voices", "light", mic="fake-mic", desktop="@DEFAULT_MONITOR@")
time.sleep(3)
eng.pause()
time.sleep(1)
eng.resume()
eng.go_live("file:" + str(stream2), "720p60")
time.sleep(4)
eng.stop_live()
time.sleep(1)
eng.stop_recording()
for _ in range(60):
    if not eng.finalizing:
        break
    time.sleep(0.5)
info2 = probe(final2)
titles = [s.get("tags", {}).get("title") for s in info2["streams"] if s["codec_type"] == "audio"]
check(titles == ["Game", "Microphone", "Computer audio"], f"three audio tracks {titles}")
print("record with voices as separate .mp3 files, through a pause")
final3 = eng.start_recording(tmp, "split", "light", mic="fake-mic", desktop="@DEFAULT_MONITOR@",
                             split_audio=True)
time.sleep(3)
eng.add_marker()
eng.pause()
time.sleep(1)
eng.resume()
time.sleep(2)
eng.stop_recording()
for _ in range(60):
    if not eng.finalizing:
        break
    time.sleep(0.5)
info3 = probe(final3)
titles3 = [s.get("tags", {}).get("title") for s in info3["streams"] if s["codec_type"] == "audio"]
check(titles3 == ["Game"], f"video keeps only the game sound {titles3}")
check(len(info3.get("chapters", [])) == 2, "chapters kept after splitting")
mp3s = engine.audio_files_for(final3)
check([p.name.split(" - ")[1] for p in mp3s] == ["Microphone.mp3", "Computer audio.mp3"],
      f"two mp3 files {[p.name for p in mp3s]}")
vdur = float(info3["format"]["duration"])
for p in mp3s:
    i = probe(p)
    d = float(i["format"]["duration"])
    st = float(i["streams"][0].get("start_time", 0))
    check(abs(d - vdur) < 0.15 and st < 0.06, f"{p.name}: {d:.2f}s vs video {vdur:.2f}s, starts {st:.3f}")

a_streams = [s for s in probe(stream2)["streams"] if s["codec_type"] == "audio"]
check(len(a_streams) == 1, "the stream gets one mixed audio track")
check(not any(k == "error" for k, _ in events), "still no error events")
eng.shutdown()
print("\nRESULT:", "FAILED" if failed else "all passed", f"(files in {tmp})")
sys.exit(1 if failed else 0)
