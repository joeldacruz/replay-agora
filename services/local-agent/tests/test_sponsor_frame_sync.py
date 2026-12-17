"""Consumidor de molduras derivadas no agente: SHA-256, cache offline, expiração→base, rollback, quadras independentes, recibo real,
compatibilidade com manifesto sem `ads`, janela preservada e integração com build_final (FFmpeg real) — tudo em pasta temporária isolada."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay_agent import sponsor_frame_sync as sfs

ARENA = "arena-0001-aaaa"
WIN = {"x": 14, "y": 34, "w": 1046, "h": 1823}                               # janela da moldura Natal v5
LAYOUT = {"frameFit": "contain", "background": "black"}


class NetErr(Exception):
    status = None


class Resp:
    def __init__(self, content):
        self.content = content


def png(color, size=(1080, 1920)):
    b = io.BytesIO()
    Image.new("RGBA", size, color).save(b, "PNG")
    return b.getvalue()


class Central:
    """Cliente fake: serve manifestos/ativos por quadra; registra recibos; pode 'cair'."""

    def __init__(self):
        self.manifests, self.assets, self.receipts, self.down, self.corrupt = {}, {}, [], False, set()

    def call(self, method, path, json=None, **kw):
        if self.down:
            raise NetErr("sem rede")
        if method == "POST":
            self.receipts.append((path, json))
            return {"ok": True}
        return self.manifests[path.rsplit("/", 1)[1]]

    def request_raw(self, method, path, timeout=60):
        if self.down:
            raise NetErr("sem rede")
        vid = path.rsplit("/", 1)[1]
        data = self.assets[vid]
        return Resp(b"x" + data[1:] if vid in self.corrupt else data)


def entry(fid="frame-natal-0001", base=(255, 0, 0, 255), ads=None, vid="ver-base-0001"):
    data = png(base)
    e = {"frameId": fid, "versionId": vid, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "width": 1080, "height": 1920,
         "out": "1080x1920", "layout": LAYOUT, "window": WIN}
    if ads is not None:
        e["ads"] = ads
    return e, data


def variant(a, b, color, vid):
    data = png(color)
    return {"from": a, "to": b, "versionId": vid, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}, data


def manifest(court, frames, default, revision="1" * 64, **extra):
    return {"schema": 1, "courtKey": court, "arenaId": ARENA, "timezone": "America/Sao_Paulo", "revision": revision, "enabled": False,
            "defaultFrameId": default, "slots": [], "frames": {e["frameId"]: e for e in frames}, **extra}


@pytest.fixture
def env(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir(mode=0o700)
    c = Central()
    return c, cache


def publish(c, court, frames_data, **kw):
    frames = [f for f, _ in frames_data]
    for f, d in frames_data:
        c.assets[f["versionId"]] = d
        for v in (f.get("ads") or {}).get("variants", []):
            pass
    c.manifests[court] = manifest(court, frames, kw.pop("default", frames[0]["frameId"]), **kw)


def with_ads(color_var=(0, 255, 0, 255), a="2026-12-20", b="2026-12-26", until="2026-12-30"):
    v, vdata = variant(a, b, color_var, "ver-ads-0001")
    e, d = entry(ads={"state": "ok", "validUntil": until, "variants": [v]})
    return e, d, vdata, v


def test_sync_downloads_base_and_variant_validates_sha_and_selects_variant_inside_window(env):
    c, cache = env
    e, d, vdata, v = with_ads()
    c.assets[v["versionId"]] = vdata
    publish(c, "QUADRA_01", [(e, d)])
    r = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert r["downloaded"] == 2 and r["switched"] and r["receipt"] == "posted"
    fr = sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22))
    assert fr["source"] == "ads" and fr["sha256"] == v["sha256"] and Path(fr["localPath"]).read_bytes() == vdata
    assert fr["window"] == WIN and fr["out"] == "1080x1920" and fr["layout"]["frameFit"] == "contain"       # janela preservada
    assert oct(os.stat(fr["localPath"]).st_mode & 0o777) == "0o600"
    assert oct(os.stat(cache / "state").st_mode & 0o777) == "0o700"


def test_receipt_is_real_and_names_what_is_actually_applied(env):
    c, cache = env
    e, d, vdata, v = with_ads()
    c.assets[v["versionId"]] = vdata
    publish(c, "QUADRA_01", [(e, d)], revision="a" * 64)
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    (path, body), = c.receipts
    assert path == "/remote/vibe-schedule/QUADRA_01/receipt"
    assert body == {"revision": "a" * 64, "versionId": v["versionId"], "sha256": v["sha256"], "ok": True}
    r2 = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert r2["receipt"] == "unchanged" and len(c.receipts) == 1                        # sem recibo repetido


def test_offline_uses_cached_snapshot_and_never_raises(env):
    c, cache = env
    e, d, vdata, v = with_ads()
    c.assets[v["versionId"]] = vdata
    publish(c, "QUADRA_01", [(e, d)])
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    c.down = True
    r = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 23))
    assert r["offline"] and not r["switched"]
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 23))["source"] == "ads"


def test_expiry_without_internet_returns_to_base_frame(env):
    c, cache = env
    e, d, vdata, v = with_ads()
    c.assets[v["versionId"]] = vdata
    publish(c, "QUADRA_01", [(e, d)])
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    c.down = True
    for day, src in ((date(2026, 12, 26), "ads"), (date(2026, 12, 27), "base"), (date(2027, 1, 5), "base")):
        fr = sfs.current_frame(cache, "QUADRA_01", ARENA, today=day)
        assert fr["source"] == src and fr["window"] == WIN
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2027, 1, 5))["sha256"] == e["sha256"]


def test_corrupted_cached_variant_falls_back_to_base_not_to_garbage(env):
    c, cache = env
    e, d, vdata, v = with_ads()
    c.assets[v["versionId"]] = vdata
    publish(c, "QUADRA_01", [(e, d)])
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    (cache / "frames" / f"{v['sha256']}.png").write_bytes(b"lixo")
    fr = sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22))
    assert fr["source"] == "base" and fr["fellBackToBase"] and fr["sha256"] == e["sha256"]
    (cache / "frames" / f"{e['sha256']}.png").unlink()
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22)) is None      # nada válido: o motor segue o legado


def test_download_with_wrong_sha_is_rejected_keeps_previous_state_and_reports_failure(env):
    c, cache = env
    e1, d1 = entry(vid="ver-base-0001")
    publish(c, "QUADRA_01", [(e1, d1)], revision="1" * 64)
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    e2, d2, vdata, v = with_ads()
    e2["versionId"], e2["sha256"] = "ver-base-0002", hashlib.sha256(d2 := png((9, 9, 9, 255))).hexdigest()
    e2["bytes"] = len(d2)
    c.assets["ver-base-0002"], c.assets[v["versionId"]] = d2, vdata
    c.corrupt.add(v["versionId"])
    publish(c, "QUADRA_01", [(e2, d2)], revision="2" * 64)
    c.assets[v["versionId"]] = vdata
    r = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert "recusado" in r["error"] and not r["switched"] and r["revision"] == "1" * 64
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22))["sha256"] == e1["sha256"]    # rollback: segue a anterior
    body = c.receipts[-1][1]
    assert body["ok"] is False and body["revision"] == "2" * 64 and body["versionId"] == v["versionId"] and body["sha256"] == v["sha256"]
    assert "em uso" in body["error"]


def test_quadras_are_independent(env):
    c, cache = env
    e1, d1 = entry(fid="frame-q1-00001", vid="ver-q1-00001")
    e2, d2 = entry(fid="frame-q2-00001", base=(0, 0, 255, 255), vid="ver-q2-00001")
    publish(c, "QUADRA_01", [(e1, d1)])
    publish(c, "QUADRA_02", [(e2, d2)])
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert sfs.current_frame(cache, "QUADRA_02", ARENA, today=date(2026, 12, 22)) is None          # Q02 ainda não sincronizou
    c.manifests["QUADRA_02"]["courtKey"] = "QUADRA_01"                                              # central errada: manifesto da outra quadra
    r = sfs.sync_court(c, cache, "QUADRA_02", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert "recusado" in r["error"] and sfs.current_frame(cache, "QUADRA_02", ARENA, today=date(2026, 12, 22)) is None
    c.manifests["QUADRA_02"]["courtKey"] = "QUADRA_02"
    sfs.sync_court(c, cache, "QUADRA_02", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22))["sha256"] == e1["sha256"]
    assert sfs.current_frame(cache, "QUADRA_02", ARENA, today=date(2026, 12, 22))["sha256"] == e2["sha256"]
    assert (cache / "state" / "QUADRA_01.manifest.json").exists() and (cache / "state" / "QUADRA_02.manifest.json").exists()


@pytest.mark.parametrize("mut", [lambda m: m.update(arenaId="outra-arena-99"), lambda m: m.update(schema=2), lambda m: m.update(timezone="UTC"),
                                 lambda m: m["frames"][next(iter(m["frames"]))].update(width=1920),
                                 lambda m: m["frames"][next(iter(m["frames"]))].update(sha256="zz"),
                                 lambda m: m["frames"][next(iter(m["frames"]))].update(window={"x": 0, "y": 0, "w": 5000, "h": 5000}),
                                 lambda m: m.update(defaultFrameId="inexistente")])
def test_invalid_manifest_is_refused_and_nothing_is_cached(env, mut):
    c, cache = env
    e, d = entry()
    publish(c, "QUADRA_01", [(e, d)])
    mut(c.manifests["QUADRA_01"])
    r = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert "error" in r and not r["switched"] and not list((cache / "frames").iterdir())
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22)) is None


def test_old_manifest_without_ads_still_works_and_malformed_ads_degrade_to_base(env):
    c, cache = env
    e, d = entry()
    publish(c, "QUADRA_01", [(e, d)])
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22))["source"] == "base"
    e["ads"] = {"state": "ok", "validUntil": "ontem", "variants": [{"lixo": 1}]}
    c.manifests["QUADRA_01"]["revision"] = "3" * 64
    r = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    assert "error" not in r and sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22))["source"] == "base"


def test_sync_requested_resends_receipt_even_if_unchanged(env):
    c, cache = env
    e, d = entry()
    publish(c, "QUADRA_01", [(e, d)])
    now = datetime(2026, 12, 22, 12, 0)
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22), now=now)
    assert len(c.receipts) == 1
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22), now=now)
    assert len(c.receipts) == 1
    c.manifests["QUADRA_01"]["syncRequestedAt"] = "2026-12-22T13:00:00Z"
    r = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22), now=datetime(2026, 12, 22, 13, 1))
    assert r["receipt"] == "posted" and len(c.receipts) == 2
    r = sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22), now=datetime(2026, 12, 22, 13, 2))
    assert r["receipt"] == "unchanged"


def test_receipt_failure_is_retried_next_cycle(env):
    c, cache = env
    e, d = entry()
    publish(c, "QUADRA_01", [(e, d)])
    orig = c.call

    def flaky(method, path, json=None, **kw):
        if method == "POST":
            raise NetErr("cai")
        return orig(method, path, json=json, **kw)
    c.call = flaky
    assert sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))["receipt"] == "pending"
    c.call = orig
    assert sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))["receipt"] == "posted"


def test_cache_dir_must_be_private_and_not_symlink(tmp_path):
    open_dir = tmp_path / "aberta"
    open_dir.mkdir(mode=0o755)
    os.chmod(open_dir, 0o755)
    with pytest.raises(sfs.FrameSyncError):
        sfs.current_frame(open_dir, "QUADRA_01", ARENA)
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(sfs.FrameSyncError):
        sfs.current_frame(link, "QUADRA_01", ARENA)


def test_tampered_snapshot_is_ignored(env):
    c, cache = env
    e, d = entry()
    publish(c, "QUADRA_01", [(e, d)])
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    snap = cache / "state" / "QUADRA_01.manifest.json"
    m = json.loads(snap.read_text())
    m["arenaId"] = "invasor-9999999"
    snap.write_text(json.dumps(m))
    assert sfs.current_frame(cache, "QUADRA_01", ARENA, today=date(2026, 12, 22)) is None


def test_unknown_court_is_refused(env):
    c, cache = env
    with pytest.raises(sfs.FrameSyncError):
        sfs.sync_court(c, cache, "QUADRA_99", expected_arena_id=ARENA)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg ausente")
def test_end_to_end_build_final_uses_derived_frame_keeping_video_window_and_duration(env, tmp_path):
    from replay_agent import legacy_engine_mp4 as eng
    c, cache = env
    e, d, vdata, v = with_ads(color_var=(0, 200, 0, 255))
    c.assets[v["versionId"]] = vdata
    publish(c, "QUADRA_01", [(e, d)])
    sfs.sync_court(c, cache, "QUADRA_01", expected_arena_id=ARENA, today=date(2026, 12, 22))
    seg = tmp_path / "seg.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=15:duration=3", "-f", "lavfi", "-i", "sine=duration=3", "-shortest", "-pix_fmt", "yuv420p", str(seg)], check=True)
    lst = tmp_path / "list.txt"
    lst.write_text(f"file '{seg}'\n")
    out = {}
    for day, name in ((date(2026, 12, 22), "ads"), (date(2027, 1, 10), "base")):
        fr = sfs.current_frame(cache, "QUADRA_01", ARENA, today=day)
        assert fr["source"] == name
        final = tmp_path / ("replay-20261222-120000-%s.mp4" % ("aaaaaaaa" if name == "ads" else "bbbbbbbb"))
        (tmp_path / f"w-{name}").mkdir()
        eng.build_final(lst, final, 0, work_dir=tmp_path / f"w-{name}", expected_duration=3, frame=fr)
        out[name] = final
        probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(final)], capture_output=True, text=True, check=True).stdout)
        vs = next(s for s in probe["streams"] if s["codec_type"] == "video")
        assert (vs["width"], vs["height"]) == (1080, 1920) and abs(float(probe["streams"][0].get("duration", 3)) - 3) < 1.5
    # a janela do vídeo é a mesma nas duas versões: o miolo da imagem é idêntico, só a arte de patrocínio muda nas bordas
    def frame_png(path):
        img = tmp_path / (path.stem + ".png")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(path), "-frames:v", "1", str(img)], check=True)
        return Image.open(img).convert("RGB")
    a, b = frame_png(out["ads"]), frame_png(out["base"])
    assert a.getpixel((540, 960)) != (0, 0, 0)
    assert a.getpixel((5, 5)) != b.getpixel((5, 5))                                                  # moldura derivada aplicada fora da janela
