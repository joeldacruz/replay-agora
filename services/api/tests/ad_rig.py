"""Cenário compartilhado (API real, banco temporário): arena A com QUADRA_01/02 vinculadas a um servidor com agente, pasta de agendas
temporária e três molduras 1080×1920 com os quatro espaços mapeados. Usado pelos testes de personalização e do consumidor do agente."""
import json

from ad_helpers import P, mk_frame, put_slots
from app.db import SessionLocal
from app.models import ArenaAgent, Court, CourtSetting, LocalServer
from app.routers import vibe_schedule as vs
from tests.test_agent_sync import reg

PZ = lambda aid: f"{P}/arenas/{aid}/personalization"


class Rig:
    pass


def make_rig(client, world, H, tmp_path, monkeypatch):
    monkeypatch.setattr(vs, "BASE", tmp_path / "vibe-schedule")
    r = Rig()
    r.root, r.world, r.client, r.A, r.dir = H("root"), world, client, world.A.id, tmp_path / "vibe-schedule"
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
    r.keys = {c.id: c.local_court_key for c in cs}
    db.close()
    r.pad = mk_frame(client, r.root, r.A, "Padrão", seed=1)
    r.nat = mk_frame(client, r.root, r.A, "Natal", seed=2)
    r.nov = mk_frame(client, r.root, r.A, "Ano Novo", seed=3)
    for f in (r.pad, r.nat, r.nov):
        assert put_slots(client, r.root, f["id"]).status_code == 200
    r.apply = lambda **kw: client.post(f"{PZ(r.A)}/apply", headers=r.root, json=kw)
    r.ov = lambda: client.get(f"{PZ(r.A)}/overview", headers=r.root).json()
    def revs():
        return {c["id"]: c["revision"] for c in r.ov()["courts"]}
    r.revs = revs
    def confirm(**kw):
        plan = r.apply(**{**kw, "dryRun": True}).json()
        return r.apply(**{**kw, "dryRun": False, "expectedRevisions": {c["courtId"]: c["revision"] for c in plan["courts"]}})
    r.confirm = confirm
    r.read = lambda cid: json.loads((r.dir / f"quadra0{list(r.keys).index(cid) + 1}.json").read_text())
    return r
