"""Vídeo de teste privado com captura real: só copia segmentos completos, mesmo processamento de build_final, limpa tudo, não toca o buffer."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay_agent import private_test_clip as ptc

from test_sponsor_frame_sync import png  # noqa: E402

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg ausente")
WIN = {"x": 14, "y": 34, "w": 1046, "h": 1823}
TID = "a" * 32


def mk_seg(path, color="red", dur=2):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:size=640x360:rate=15:duration={dur}", "-f", "lavfi", "-i", f"sine=duration={dur}",
                    "-shortest", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", str(path)], check=True)


class Client:
    def __init__(self, frame):
        self.frame, self.calls, self.uploaded = frame, [], None

    def request_raw(self, method, path, content=b"", headers=None, timeout=60):
        self.calls.append((method, path))
        if method == "GET":
            return type("R", (), {"content": self.frame})()
        self.uploaded = (content, headers)
        return type("R", (), {"content": b"{}"})()

    def call(self, method, path, json=None, timeout=30):
        self.calls.append((method, path, json))
        return {"ok": True}


def task(frame, seconds=6, key="QUADRA_01"):
    return {"id": TID, "kind": "ad_test_clip", "params": {"taskId": TID, "courtId": "c" * 8, "courtKey": key, "seconds": seconds, "frameId": "f" * 8,
            "frame": {"sha256": hashlib.sha256(frame).hexdigest(), "bytes": len(frame), "width": 1080, "height": 1920, "out": "1080x1920",
                      "layout": {"frameFit": "contain", "background": "black"}, "window": WIN}}}


@pytest.fixture
def env(tmp_path):
    buf = tmp_path / "buffer"
    buf.mkdir()
    now = time.time()
    for i in range(8):                                               # 8 segmentos de 2 s; os 2 mais novos ainda "em escrita"
        p = buf / f"seg-{i:02d}.mp4"
        mk_seg(p, ["red", "green", "blue", "yellow"][i % 4])
        os.utime(p, (now - (80 - i * 10), now - (80 - i * 10)))
    for name in ("seg-06.mp4", "seg-07.mp4"):
        os.utime(buf / name, (now - 1, now - 1))
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    return buf, work, tmp_path


def cfg(buf, **kw):
    return {"QUADRA_01": {"bufferDir": str(buf), "glob": "seg-*.mp4", "segmentSeconds": 2, "angle": 0, **kw}}


def test_builds_real_clip_from_complete_segments_only_and_cleans_up(env):
    buf, work, tmp = env
    frame = png((10, 20, 200, 255))
    before = {p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime) for p in buf.iterdir()}
    c = Client(frame)
    r = ptc.run_task(c, task(frame, 6), cfg(buf), work_root=work)
    assert r["ok"] and r["segments"] == 3 and abs(r["duration"] - 6) < 1.5
    data, headers = c.uploaded
    assert headers["X-Clip-Sha256"] == hashlib.sha256(data).hexdigest() and data[4:8] == b"ftyp"
    assert list(work.iterdir()) == []                                                  # nada sobra local
    assert before == {p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime) for p in buf.iterdir()}   # buffer intocado
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", "/dev/stdin"], input=data, capture_output=True).stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (1080, 1920) and any(s["codec_type"] == "audio" for s in info["streams"])


def test_missing_buffer_dir_is_a_clean_error():
    with pytest.raises(ptc.ClipError):
        ptc.pick_segments("/nonexistent-dir-xyz", "*.mp4", 2)


def test_pick_segments_skips_fresh_symlink_empty_and_orders_newest_first(tmp_path):
    now = time.time()
    (tmp_path / "a.mp4").write_bytes(b"x")
    (tmp_path / "b.mp4").write_bytes(b"x")
    (tmp_path / "fresh.mp4").write_bytes(b"x")
    (tmp_path / "empty.mp4").write_bytes(b"")
    (tmp_path / "lnk.mp4").symlink_to(tmp_path / "a.mp4")
    os.utime(tmp_path / "a.mp4", (now - 50, now - 50))
    os.utime(tmp_path / "b.mp4", (now - 20, now - 20))
    os.utime(tmp_path / "empty.mp4", (now - 50, now - 50))
    os.utime(tmp_path / "fresh.mp4", (now - 1, now - 1))
    assert [p.name for p in ptc.pick_segments(tmp_path, "*.mp4", 2, now)] == ["b.mp4", "a.mp4"]


def test_not_enough_buffer_reports_failure_without_upload_and_cleans(env):
    buf, work, tmp = env
    frame = png((1, 2, 3, 255))
    c = Client(frame)
    r = ptc.run_task(c, task(frame, 60), cfg(buf), work_root=work)
    assert not r["ok"] and "buffer tem só" in r["error"] and c.uploaded is None
    assert c.calls[-1][1] == f"/remote/tasks/{TID}/result" and c.calls[-1][2]["ok"] is False
    assert list(work.iterdir()) == []


def test_tampered_frame_is_refused_before_any_ffmpeg(env):
    buf, work, tmp = env
    frame = png((1, 2, 3, 255))
    t = task(frame)
    c = Client(frame + b"x")
    r = ptc.run_task(c, t, cfg(buf), work_root=work)
    assert not r["ok"] and "moldura recusada" in r["error"] and c.uploaded is None and list(work.iterdir()) == []


@pytest.mark.parametrize("mut", [lambda t: t.update(kind="camera_test"), lambda t: t["params"].update(courtKey="QUADRA_09"), lambda t: t["params"].update(seconds=3),
                                 lambda t: t["params"].update(seconds=61), lambda t: t["params"]["frame"].update(width=1920), lambda t: t.update(id="zz"),
                                 lambda t: t["params"].update(taskId="b" * 32)])
def test_invalid_task_is_refused(env, mut):
    buf, work, tmp = env
    frame = png((1, 2, 3, 255))
    t = task(frame)
    mut(t)
    r = ptc.run_task(Client(frame), t, cfg(buf), work_root=work)
    assert not r["ok"]


def test_court_without_buffer_config_and_open_work_dir_are_refused(env):
    buf, work, tmp = env
    frame = png((1, 2, 3, 255))
    assert not ptc.run_task(Client(frame), task(frame, key="QUADRA_02"), cfg(buf), work_root=work)["ok"]
    os.chmod(work, 0o755)
    assert not ptc.run_task(Client(frame), task(frame), cfg(buf), work_root=work)["ok"]


def test_rotation_angle_is_applied_in_same_encode(env):
    buf, work, tmp = env
    frame = png((1, 2, 3, 255))
    c = Client(frame)
    r = ptc.run_task(c, task(frame, 4), cfg(buf, angle=180), work_root=work)
    assert r["ok"] and c.uploaded is not None
