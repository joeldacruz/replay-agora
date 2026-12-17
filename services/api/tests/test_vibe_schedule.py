"""Agenda sazonal de molduras (`vibe_schedule`): regras puras, rotas do Portal (arquivo privado, concorrência, segurança), rota em lote
com restauração e rotas do agente (manifesto/ativos e isolamento por arena). Pasta de agendas SEMPRE temporária (BASE trocada)."""
import hashlib
import json
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from ad_helpers import P, frame_png, mk_frame
from app.db import SessionLocal
from app.models import ArenaAgent, AuditLog, Court, CourtSetting, LocalServer
from app.routers import vibe_schedule as vs
from app.routers.vibe_schedule_rules import MAX_SLOTS, normalize, select_frame
from tests.test_agent_sync import BASE as AGENT, ah, reg

F1, F2, F3 = "frame0001", "frame0002", "frame0003"


# ------------------------------------------------------------------------------------------------ regras puras
@pytest.mark.parametrize("bad", [
    None, [], {"enabled": "sim"}, {"enabled": True}, {"enabled": True, "defaultFrameId": "curto"}, {"enabled": False, "defaultFrameId": "x" * 81},
    {"slots": "x"}, {"slots": [{"start": "2026-12-01", "end": "2026-12-02"}]}, {"slots": [{"start": "2026-12-01", "end": "2026-12-02", "frameId": F1, "x": 1}]},
    {"slots": [{"start": "2026-12-01", "end": "2026-12-02", "frameId": 5}]}, {"slots": [{"start": "01/12/2026", "end": "2026-12-02", "frameId": F1}]},
    {"slots": [{"start": "2026-02-30", "end": "2026-03-02", "frameId": F1}]}, {"slots": [{"start": "2026-12-05", "end": "2026-12-01", "frameId": F1}]},
    {"slots": [{"start": "2026-1-1", "end": "2026-12-02", "frameId": F1}]}, {"slots": [{"start": "2026-01-01", "end": "2028-06-01", "frameId": F1}]},
    {"slots": [{"start": "2026-12-01", "end": "2026-12-10", "frameId": F1}, {"start": "2026-12-10", "end": "2026-12-12", "frameId": F2}]},
    {"slots": [{"start": f"2026-{m:02d}-01", "end": f"2026-{m:02d}-02", "frameId": F1} for m in range(1, 13)] + [{"start": "2027-01-01", "end": "2027-01-02", "frameId": F1}]},
])
def test_normalize_rejects_invalid_schedules(bad):
    with pytest.raises(ValueError):
        normalize(bad)


def test_normalize_sorts_and_select_frame_is_inclusive_and_uses_sao_paulo_time():
    n = normalize({"enabled": True, "defaultFrameId": F1, "slots": [{"start": "2026-12-26", "end": "2027-01-01", "frameId": F3},
                                                                       {"start": "2026-12-01", "end": "2026-12-25", "frameId": F2}]})
    assert [s["frameId"] for s in n["slots"]] == [F2, F3]
    at = lambda *a, tz="America/Sao_Paulo": datetime(*a, tzinfo=ZoneInfo(tz))
    assert select_frame(n, at(2026, 12, 1, 0, 0)) == (F2, "seasonal") and select_frame(n, at(2026, 12, 25, 23, 59)) == (F2, "seasonal")
    assert select_frame(n, at(2026, 12, 26, 0, 0)) == (F3, "seasonal") and select_frame(n, at(2027, 1, 1, 23, 59)) == (F3, "seasonal")
    assert select_frame(n, at(2027, 1, 2, 0, 0)) == (F1, "default") and select_frame(n, at(2026, 11, 30, 23, 59)) == (F1, "default")
    assert select_frame(n, at(2026, 12, 26, 2, 0, tz="UTC")) == (F2, "seasonal")        # 02:00 UTC = 23:00 de 25/12 em São Paulo
    assert select_frame({**n, "enabled": False}, at(2026, 12, 10, 12, 0)) == (F1, "default")
    with pytest.raises(ValueError):
        select_frame(n, datetime(2026, 12, 10, 12, 0))


# ------------------------------------------------------------------------------------------------ rotas
class Rig:
    pass


@pytest.fixture
def rig(client, world, H, tmp_path, monkeypatch):
    monkeypatch.setattr(vs, "BASE", tmp_path / "vibe")
    r = Rig()
    r.root, r.world, r.client, r.A, r.dir = H("root"), world, client, world.A.id, tmp_path / "vibe"
    db = SessionLocal()
    cs = db.query(Court).filter_by(arena_id=world.A.id).order_by(Court.number).all()
    for i, c in enumerate(cs, 1):
        c.local_court_key = f"QUADRA_0{i}"
    reg(client, world, "A")
    ag = db.query(ArenaAgent).filter_by(arena_id=world.A.id).one()
    srv = LocalServer(arena_id=world.A.id, name="srv", agent_id=ag.id)
    db.add(srv)
    db.flush()
    for c in cs:
        db.add(CourtSetting(court_id=c.id, arena_id=world.A.id, server_id=srv.id))
    db.commit()
    r.courts = [c.id for c in cs]
    db.close()
    r.f1, r.f2 = mk_frame(client, r.root, r.A, "Padrão", seed=1), mk_frame(client, r.root, r.A, "Natal", seed=2)
    r.url = lambda cid: f"{P}/courts/{cid}/vibe-schedule"
    r.get = lambda cid=None: client.get(r.url(cid or r.courts[0]), headers=r.root)
    def put(cid=None, **kw):
        cid = cid or r.courts[0]
        cur = r.get(cid).json()
        body = {"enabled": True, "defaultFrameId": r.f1["id"], "slots": [], "expectedRevision": cur["revision"], **kw}
        return client.put(r.url(cid), headers=r.root, json=body)
    r.put = put
    return r


def test_portal_requires_global_admin_and_only_supports_the_two_courts(rig, H):
    for who in ("a_admin_arena", "a_op_arena", "a_user"):
        assert rig.client.get(rig.url(rig.courts[0]), headers=H(who)).status_code in (401, 403)
    assert rig.client.get(rig.url(rig.courts[0])).status_code == 401
    db = SessionLocal()
    db.get(Court, rig.courts[1]).local_court_key = "OUTRA_QUADRA"
    db.commit()
    db.close()
    assert rig.get(rig.courts[1]).status_code == 404                                      # fora do piloto QUADRA_01/02
    assert rig.get("0" * 32).status_code == 404


def test_save_persists_private_file_audit_and_selects_by_date(rig):
    assert rig.get().json()["revision"] == "new" and rig.get().json()["enabled"] is False
    r = rig.put(slots=[{"start": "2026-12-01", "end": "2026-12-25", "frameId": rig.f2["id"]}])
    assert r.status_code == 200 and len(r.json()["revision"]) == 64
    f = rig.dir / "quadra01.json"
    assert f.stat().st_mode & 0o777 == 0o600 and rig.dir.stat().st_mode & 0o777 == 0o700
    data = json.loads(f.read_text())
    assert data["arenaId"] == rig.A and data["courtId"] == rig.courts[0] and hashlib.sha256(f.read_bytes()).hexdigest() == r.json()["revision"]
    got = rig.get().json()
    assert got["revision"] == r.json()["revision"] and got["timezone"] == "America/Sao_Paulo" and got["selectedSource"] in ("seasonal", "default")
    db = SessionLocal()
    assert db.query(AuditLog).filter_by(action="platform.vibe_schedule_saved", resource_id=rig.courts[0]).count() == 1
    db.close()
    assert list(rig.dir.glob(".agenda-*")) == []                                          # sem temporários


def test_save_validation_concurrency_and_frame_rules(rig, world):
    ok = rig.put()
    assert ok.status_code == 200
    assert rig.client.put(rig.url(rig.courts[0]), headers=rig.root, json={"enabled": True, "defaultFrameId": rig.f1["id"], "slots": [], "expectedRevision": "0" * 64}).status_code == 409
    assert rig.client.put(rig.url(rig.courts[0]), headers=rig.root, json={"enabled": True, "defaultFrameId": rig.f1["id"], "slots": []}).status_code == 422   # sem revisão
    assert rig.put(defaultFrameId=None, enabled=False).status_code == 422                 # não permite remover a padrão ("desativar com segurança")
    assert rig.put(defaultFrameId="0" * 32).status_code == 422                            # moldura inexistente
    other = mk_frame(rig.client, rig.root, world.B.id, "Outra arena")
    assert rig.put(defaultFrameId=other["id"]).status_code == 422                         # moldura de outra arena
    wide = rig.client.post(f"{P}/frames", headers=rig.root, data={"arenaId": rig.A, "name": "Horizontal", "orientation": "horizontal"},
                           files={"file": ("m.png", frame_png((960, 540)), "image/png")}).json()[0]
    assert rig.put(defaultFrameId=wide["id"]).status_code == 422                          # só vertical 1080×1920
    rig.client.patch(f"{P}/frames/{rig.f2['id']}", headers=rig.root, json={"available": False})
    assert rig.put(slots=[{"start": "2026-12-01", "end": "2026-12-02", "frameId": rig.f2["id"]}]).status_code == 422
    assert rig.put(slots=[{"start": "2026-12-01", "end": "2026-12-02", "frameId": rig.f1["id"], "x": 1}]).status_code == 422
    assert rig.put(extra=1).status_code == 200                                            # campos extras no topo são ignorados (comportamento atual preservado)


@pytest.mark.parametrize("attack", ["symlink", "open_perms", "corrupt", "other_court", "dir_symlink"])
def test_unsafe_or_foreign_schedule_files_are_refused(rig, tmp_path, attack):
    assert rig.put().status_code == 200
    f = rig.dir / "quadra01.json"
    if attack == "symlink":
        target = tmp_path / "alvo.json"
        target.write_bytes(f.read_bytes())
        os.chmod(target, 0o600)
        f.unlink()
        f.symlink_to(target)
    elif attack == "open_perms":
        os.chmod(f, 0o644)
    elif attack == "corrupt":
        f.write_text("{não é json")
    elif attack == "other_court":
        d = json.loads(f.read_text())
        d["courtId"] = rig.courts[1]
        f.write_text(json.dumps(d))
        os.chmod(f, 0o600)
    else:
        real = tmp_path / "pasta-real"
        rig.dir.rename(real)
        rig.dir.symlink_to(real)
    r = rig.get()
    assert r.status_code in (409, 503)
    body = {"enabled": True, "defaultFrameId": rig.f1["id"], "slots": [], "expectedRevision": "new"}
    assert rig.client.put(rig.url(rig.courts[0]), headers=rig.root, json=body).status_code in (409, 503)      # nunca sobrescreve arquivo suspeito em silêncio


def test_bulk_save_is_all_or_nothing_and_checks_revisions(rig, monkeypatch):
    url = f"{P}/arenas/{rig.A}/vibe-schedules/bulk"
    revs = lambda: {cid: rig.get(cid).json()["revision"] for cid in rig.courts}
    body = lambda **kw: {"enabled": True, "defaultFrameId": rig.f1["id"], "slots": [], "expectedRevisions": revs(), **kw}
    assert rig.client.put(url, headers=rig.root, json=body(expectedRevisions={rig.courts[0]: "new"})).status_code == 409        # lista de quadras incompleta
    assert rig.client.put(url, headers=rig.root, json=body(expectedRevisions={c: "0" * 64 for c in rig.courts})).status_code == 409
    r = rig.client.put(url, headers=rig.root, json=body())
    assert r.status_code == 200
    assert json.loads((rig.dir / "quadra01.json").read_text())["defaultFrameId"] == rig.f1["id"] and (rig.dir / "quadra02.json").exists()
    before = {n: (rig.dir / n).read_bytes() for n in ("quadra01.json", "quadra02.json")}
    real, n = os.replace, {"c": 0}

    def flaky(src, dst, *a, **k):
        if str(dst).endswith(("quadra01.json", "quadra02.json")):
            n["c"] += 1
            if n["c"] == 2:
                raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)
    monkeypatch.setattr(os, "replace", flaky)
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, raise_server_exceptions=False) as c2:
        bad = c2.put(url, headers=rig.root, json=body(defaultFrameId=rig.f2["id"]))
    monkeypatch.setattr(os, "replace", real)
    assert bad.status_code >= 500
    assert {k: (rig.dir / k).read_bytes() for k in before} == before                        # nenhuma quadra meio-aplicada


def test_agent_manifest_assets_and_isolation(rig, client, world):
    assert rig.put(slots=[{"start": "2026-12-01", "end": "2026-12-25", "frameId": rig.f2["id"]}]).status_code == 200
    hdr = ah(world, "A")
    m = client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_01", headers=hdr).json()
    assert m["courtKey"] == "QUADRA_01" and m["arenaId"] == rig.A and m["timezone"] == "America/Sao_Paulo" and m["defaultFrameId"] == rig.f1["id"]
    assert set(m["frames"]) == {rig.f1["id"], rig.f2["id"]} and m["frames"][rig.f1["id"]]["out"] == "1080x1920"
    e = m["frames"][rig.f2["id"]]
    a = client.get(f"{AGENT}/remote/vibe-schedule/assets/{e['versionId']}", headers=hdr)
    assert a.status_code == 200 and hashlib.sha256(a.content).hexdigest() == e["sha256"] and a.headers["cache-control"] == "private, no-store"
    assert client.get(f"{AGENT}/remote/vibe-schedule/assets/{'0' * 32}", headers=hdr).status_code == 404
    assert client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_02", headers=hdr).json()["frames"] == {}      # quadra sem agenda: sem molduras
    assert client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_09", headers=hdr).status_code == 404
    assert client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_01").status_code == 401
    reg(client, world, "B")
    hb = ah(world, "B")
    assert client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_01", headers=hb).status_code == 404            # agente de outra arena
    assert client.get(f"{AGENT}/remote/vibe-schedule/assets/{e['versionId']}", headers=hb).status_code == 404
    assert (rig.dir / "quadra01.json").exists() is True
