"""Vídeo de teste privado com captura real (lado central): pedido só por global_admin, entrega só ao agente do servidor certo com filtro `kinds`,
upload validado, reprodução/download autenticados, expiração em 24 h, e nenhum evento/galeria/fila."""
import hashlib
import os
import subprocess
import time

import pytest

from app import storage
from app.db import SessionLocal
from app.models import AgentTask, AuditLog, ReplayEvent, Video
from tests.test_agent_sync import BASE as AGENT, ah

PZ = lambda a: f"/api/platform/arenas/{a}/personalization"


@pytest.fixture
def rig(client, world, H, tmp_path, monkeypatch):
    from ad_rig import make_rig
    return make_rig(client, world, H, tmp_path, monkeypatch)


def mp4(tmp_path, w=1080, h=1920, secs=3, codec="libx264"):
    out = tmp_path / f"c{w}x{h}.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=25:duration={secs}", "-f", "lavfi", "-i", f"sine=duration={secs}",
                    "-shortest", "-c:v", codec, "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)], check=True)
    return out.read_bytes()


def order(rig, **kw):
    return rig.client.post(f"{PZ(rig.A)}/real-test", headers=rig.root, json={"courtId": rig.courts[0], "frameId": rig.pad["id"], **kw})


def next_task(rig, kinds="ad_test_clip"):
    return rig.client.get(f"{AGENT}/remote/tasks/next" + (f"?kinds={kinds}" if kinds else ""), headers=ah(rig.world, "A"))


def upload(rig, tid, data, sha=None, headers=None):
    h = {**ah(rig.world, "A"), "X-Clip-Sha256": sha or hashlib.sha256(data).hexdigest(), "Content-Type": "video/mp4", **(headers or {})}
    return rig.client.post(f"{AGENT}/remote/test-clips/{tid}", headers=h, content=data)


def test_full_flow_order_deliver_frame_upload_play_download_and_privacy(rig, tmp_path):
    db = SessionLocal()
    n_ev, n_vid = db.query(ReplayEvent).count(), db.query(Video).count()
    db.close()
    r = order(rig)
    assert r.status_code == 201, r.text
    body = r.json()
    tid = body["taskId"]
    assert body["status"] == "pending" and body["private"] and body["seconds"] >= 4
    t = next_task(rig)
    assert t.status_code == 200 and t.json()["kind"] == "ad_test_clip" and t.json()["params"]["courtKey"] == "QUADRA_01"
    fr = t.json()["params"]["frame"]
    assert fr["out"] == "1080x1920" and fr["window"]["w"] > 0
    img = rig.client.get(f"{AGENT}/remote/test-clips/{tid}/frame", headers=ah(rig.world, "A"))
    assert img.status_code == 200 and hashlib.sha256(img.content).hexdigest() == fr["sha256"] and len(img.content) == fr["bytes"]
    assert rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json()["status"] == "delivered"
    data = mp4(tmp_path)
    assert upload(rig, tid, data).status_code == 200
    st = rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json()
    assert st["status"] == "done" and st["url"] and st["downloadUrl"].endswith("?download=1") and st["expiresAt"]
    play = rig.client.get(st["url"], headers=rig.root)
    assert play.status_code == 200 and play.content == data and "inline" in play.headers["content-disposition"] and play.headers["cache-control"] == "private, no-store"
    dl = rig.client.get(st["downloadUrl"], headers=rig.root)
    assert dl.status_code == 200 and "attachment" in dl.headers["content-disposition"]
    assert rig.client.get(st["url"]).status_code in (401, 403)
    assert not rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json().get("error")
    db = SessionLocal()
    assert db.query(ReplayEvent).count() == n_ev and db.query(Video).count() == n_vid                        # sem evento/galeria/fila
    acts = {a.action for a in db.query(AuditLog)}
    assert {"platform.personalization_real_test_requested", "agent.personalization_real_test_uploaded", "platform.personalization_test_video_download"} <= acts
    db.close()
    assert not (storage.root() / "x").exists()
    assert upload(rig, tid, data).status_code == 409                                                           # tarefa já concluída


def test_default_tasks_next_never_delivers_clip_orders_to_old_agents(rig):
    order(rig)
    assert next_task(rig, kinds=None).status_code == 204
    assert next_task(rig, kinds="camera_test,ping").status_code == 204
    assert next_task(rig).status_code == 200


def test_only_global_admin_can_order_or_view_and_other_arena_cannot_download(rig, world, H):
    for who in ("a_user", "a_admin_arena", "a_op_arena", "b_admin_arena"):
        assert rig.client.post(f"{PZ(rig.A)}/real-test", headers=H(who), json={"courtId": rig.courts[0]}).status_code in (401, 403, 404), who
    assert rig.client.post(f"{PZ(rig.A)}/real-test", json={"courtId": rig.courts[0]}).status_code in (401, 403)
    tid = order(rig).json()["taskId"]
    assert rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=H("a_admin_arena")).status_code in (401, 403)
    assert rig.client.get(f"{PZ(world.B.id)}/real-tests/{tid}", headers=rig.root).status_code == 404            # id de outra arena
    next_task(rig)
    assert rig.client.get(f"{AGENT}/remote/test-clips/{tid}/frame", headers=ah(world, "B")).status_code in (404, 409)
    assert upload(rig, tid, b"x" * 2000).status_code in (404, 409, 413, 422, 401)


def test_one_active_order_per_server_and_inactive_or_invalid_requests(rig):
    assert order(rig).status_code == 201
    r = order(rig)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "test_in_progress"
    assert order(rig, day="2026-02-30").status_code in (409, 422)
    assert rig.client.post(f"{PZ(rig.A)}/real-test", headers=rig.root, json={"courtId": rig.courts[0], "extra": 1}).status_code == 422


@pytest.mark.parametrize("case", ["sha", "dims", "garbage", "tiny", "wrongcodec"])
def test_upload_validation(rig, tmp_path, case):
    tid = order(rig).json()["taskId"]
    next_task(rig)
    if case == "sha":
        r = upload(rig, tid, mp4(tmp_path), sha="0" * 64)
    elif case == "dims":
        r = upload(rig, tid, mp4(tmp_path, 640, 360))
    elif case == "garbage":
        r = upload(rig, tid, b"\x00" * 5000)
    elif case == "tiny":
        r = upload(rig, tid, b"abc")
    else:
        r = upload(rig, tid, mp4(tmp_path, codec="mpeg4"))
    assert r.status_code in (413, 422), (case, r.text)
    assert rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json()["status"] == "delivered"


def test_upload_requires_delivered_task_and_agent_failure_is_reported(rig, tmp_path):
    tid = order(rig).json()["taskId"]
    assert upload(rig, tid, mp4(tmp_path)).status_code == 409                                                   # ainda não entregue
    next_task(rig)
    r = rig.client.post(f"{AGENT}/remote/tasks/{tid}/result", headers=ah(rig.world, "A"), json={"ok": False, "result": {}, "error": "buffer tem só 3.0s completos"})
    assert r.status_code == 200
    st = rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json()
    assert st["status"] == "failed" and "buffer" in st["error"]
    assert order(rig).status_code == 201                                                                         # falha libera novo pedido


def test_clip_expires_after_24h_even_without_cleanup(rig, tmp_path):
    tid = order(rig).json()["taskId"]
    next_task(rig)
    upload(rig, tid, mp4(tmp_path))
    st = rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json()
    path = storage.path_for(storage.make_key(rig.A, "adtests", f"{st['renderId']}.mp4"))
    old = time.time() - 24 * 3600 - 5
    os.utime(path, (old, old))
    assert rig.client.get(st["url"], headers=rig.root).status_code == 404 and not path.exists()
    assert rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json()["status"] in ("done", "expired")


def test_expired_order_is_not_delivered(rig):
    tid = order(rig).json()["taskId"]
    db = SessionLocal()
    t = db.get(AgentTask, tid)
    from datetime import timedelta
    from app.db import utcnow
    t.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    db.close()
    assert next_task(rig).status_code == 204
    assert rig.client.get(f"{PZ(rig.A)}/real-tests/{tid}", headers=rig.root).json()["status"] == "expired"
