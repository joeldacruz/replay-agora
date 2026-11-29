"""Duração do replay por quadra: Gestão -> API -> agente (contrato) -> confirmação.

Cobre validação estrita, autorização/isolamento por arena, auditoria, idempotência, versões, agente offline e recuperação,
persistência e que 'aplicado' só existe com confirmação do agente (valor lido do motor)."""
from datetime import timedelta

from app.db import SessionLocal, utcnow
from app.models import ArenaAgent, AuditLog, Court, CourtReplayDuration, CourtSetting, LocalServer
from tests.test_agent_sync import BASE, ah, reg

REMOTE = BASE + "/remote"


def link(client, world, tag="A", keys=("01", "02")):
    """Registra o agente da arena e vincula servidor + quadras (como o Portal Dev faria)."""
    reg(client, world, tag)
    db = SessionLocal()
    try:
        arena = getattr(world, tag)
        ag = db.query(ArenaAgent).filter_by(arena_id=arena.id).one()
        srv = LocalServer(arena_id=arena.id, name=f"srv-{tag}", agent_id=ag.id)
        db.add(srv)
        db.flush()
        out = {}
        for c in db.query(Court).filter_by(arena_id=arena.id).order_by(Court.number):
            db.add(CourtSetting(court_id=c.id, arena_id=arena.id, server_id=srv.id))
            out[c.number] = c.id
        db.commit()
        return srv.id, out
    finally:
        db.close()


def put(client, h, arena_id, court_id, seconds, **extra):
    return client.put(f"/api/arena/{arena_id}/courts/{court_id}/replay-duration", headers=h, json={"seconds": seconds, **extra})


def getd(client, h, arena_id, court_id):
    return client.get(f"/api/arena/{arena_id}/courts/{court_id}/replay-duration", headers=h)


def agent_items(client, world, tag="A"):
    r = client.get(REMOTE + "/replay-duration", headers=ah(world, tag))
    assert r.status_code == 200, r.text
    return r.json()


def result(client, world, key, version, seconds, ok=True, observed=None, error=None, tag="A"):
    return client.post(f"{REMOTE}/replay-duration/{key}/result", headers=ah(world, tag),
                       json={"version": version, "requestedS": seconds, "ok": ok, "observedS": observed, "error": error})


def test_default_is_15_only_when_nothing_configured(client, world, H):
    _, courts = link(client, world)
    d = getd(client, H("a_admin_arena"), world.A.id, courts[1]).json()
    assert (d["seconds"], d["state"], d["configured"], d["version"], d["appliedS"]) == (15, "default", False, 0, None)
    assert d["options"] == [10, 15, 20, 30] and d["linked"] is True


def test_only_allowed_values_and_strict_types(client, world, H):
    _, courts = link(client, world)
    h, aid, cid = H("a_admin_arena"), world.A.id, courts[2]
    for bad in (0, 9, 12, 25, 45, 60, -20, "20", 20.0, 20.5, True, None, [20], {"a": 1}):
        assert put(client, h, aid, cid, bad).status_code == 422, bad
    assert client.put(f"/api/arena/{aid}/courts/{cid}/replay-duration", headers=h, json={}).status_code == 422
    assert put(client, h, aid, cid, 20, cmd="rm -rf /").status_code == 422           # campos extras (ex.: comando) recusados
    db = SessionLocal()
    assert db.query(CourtReplayDuration).count() == 0 and db.get(CourtSetting, cid).pre_s == 15.0
    for ok in (10, 15, 20, 30):
        r = put(client, h, aid, cid, ok)
        assert r.status_code == 200 and r.json()["seconds"] == ok and r.json()["state"] == "pending", r.text
    db.close()


def test_authorization_and_arena_isolation(client, world, H):
    _, ca = link(client, world, "A")
    _, cb = link(client, world, "B")
    aid, bid = world.A.id, world.B.id
    assert put(client, H("a_op_arena"), aid, ca[1], 20).status_code == 403          # operador não altera
    assert getd(client, H("a_op_arena"), aid, ca[1]).status_code == 200              # mas consulta
    assert put(client, H("a_user"), aid, ca[1], 20).status_code in (401, 403)         # app do jogador
    assert client.put(f"/api/arena/{aid}/courts/{ca[1]}/replay-duration", json={"seconds": 20}).status_code == 401
    assert put(client, H("b_admin_arena"), aid, ca[1], 20).status_code == 404         # gestor de outra arena
    assert put(client, H("a_admin_arena"), aid, cb[1], 20).status_code == 404         # quadra de outra arena no contexto da própria
    assert put(client, H("a_admin_arena"), bid, cb[1], 20).status_code == 404         # arena sem vínculo
    assert client.get(f"/api/arena/{bid}/replay-durations", headers=H("a_admin_arena")).status_code == 404
    db = SessionLocal()
    assert db.query(CourtReplayDuration).count() == 0 and db.get(CourtSetting, cb[1]).pre_s == 15.0
    assert put(client, H("root"), aid, ca[1], 30).status_code == 403                  # token do Portal não opera a Gestão (fronteira dos apps)
    assert db.query(CourtReplayDuration).count() == 0
    db.close()


def test_change_is_scoped_to_one_court_and_audited(client, world, H):
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    assert put(client, h, aid, courts[2], 20).status_code == 200
    lst = client.get(f"/api/arena/{aid}/replay-durations", headers=h).json()
    assert lst["canEdit"] is True
    by = {c["number"]: c for c in lst["courts"]}
    assert (by[1]["seconds"], by[1]["state"]) == (15, "default") and (by[2]["seconds"], by[2]["state"]) == (20, "pending")
    assert client.get(f"/api/arena/{aid}/replay-durations", headers=H("a_op_arena")).json()["canEdit"] is False
    db = SessionLocal()
    rows = db.query(AuditLog).filter_by(action="court.replay_duration.set").all()
    assert len(rows) == 1 and rows[0].resource_id == courts[2] and rows[0].arena_id == aid and rows[0].actor_id == world.uid["a_admin"]
    assert '"seconds": 20' in rows[0].changed_fields
    db.close()


def test_unlinked_or_inactive_court_is_refused(client, world, H):
    h, aid = H("a_admin_arena"), world.A.id
    cid = client.get(f"/api/arena/{aid}/courts", headers=h).json()[0]["id"]
    r = put(client, h, aid, cid, 20)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "court_not_linked"
    _, courts = link(client, world)
    db = SessionLocal()
    db.get(Court, courts[1]).status = "maintenance"
    db.commit()
    db.close()
    assert put(client, h, aid, courts[1], 20).json()["detail"]["code"] == "court_inactive"


def test_full_flow_applied_only_after_agent_confirmation(client, world, H):
    srv, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    d = put(client, h, aid, courts[2], 20).json()
    assert d["state"] == "pending" and d["appliedS"] is None and d["version"] == 1
    # agente busca; reentrega enquanto não confirmar (resposta perdida / reinício do agente)
    first = agent_items(client, world)
    assert first["serverId"] == srv and first["arenaId"] == aid
    assert first["items"] == [{"courtKey": "A_02", "version": 1, "seconds": 20}]
    assert set(first) == {"serverId", "arenaId", "items"}                              # nada de comando/caminho
    assert agent_items(client, world)["items"] == first["items"]
    assert getd(client, h, aid, courts[2]).json()["state"] == "delivered"
    assert getd(client, h, aid, courts[2]).json()["appliedS"] is None
    # confirmação sem leitura do motor igual ao pedido é rejeitada
    assert result(client, world, "A_02", 1, 20, True, observed=None).status_code == 422
    assert result(client, world, "A_02", 1, 20, True, observed=15).status_code == 422
    assert getd(client, h, aid, courts[2]).json()["state"] == "delivered"
    r = result(client, world, "A_02", 1, 20, True, observed=20)
    assert r.status_code == 200 and r.json()["status"] == "applied"
    d = getd(client, h, aid, courts[2]).json()
    assert (d["state"], d["appliedS"], d["seconds"]) == ("applied", 20, 20) and d["appliedAt"]
    assert result(client, world, "A_02", 1, 20, True, observed=20).json()["duplicate"] is True    # repetição idempotente
    assert agent_items(client, world)["items"] == []
    # PUT repetido do mesmo valor não cria nova ordem
    again = put(client, h, aid, courts[2], 20).json()
    assert again["unchanged"] is True and again["version"] == 1 and again["state"] == "applied"


def test_new_request_supersedes_and_stale_result_is_ignored(client, world, H):
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    put(client, h, aid, courts[1], 10)
    agent_items(client, world)
    assert put(client, h, aid, courts[1], 30).json()["version"] == 2
    r = result(client, world, "A_01", 1, 10, True, observed=10)                       # resposta atrasada da ordem antiga
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_version"
    d = getd(client, h, aid, courts[1]).json()
    assert d["state"] == "pending" and d["seconds"] == 30 and d["appliedS"] is None
    assert agent_items(client, world)["items"] == [{"courtKey": "A_01", "version": 2, "seconds": 30}]
    assert result(client, world, "A_01", 2, 10, True, observed=10).status_code == 422  # valor diferente do pedido
    assert put(client, h, aid, courts[1], 15, expectedVersion=1).status_code == 409    # editor desatualizado


def test_failure_is_reported_retryable_and_never_shown_as_applied(client, world, H):
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    put(client, h, aid, courts[2], 20)
    agent_items(client, world)
    secret = "rtsp://admin:S3nha@192.168.1.5/x"
    assert result(client, world, "A_02", 1, 20, False, observed=15, error="falhou " + secret).status_code == 200
    d = getd(client, h, aid, courts[2]).json()
    assert d["state"] == "failed" and d["appliedS"] is None and "S3nha" not in (d["error"] or "") and d["error"]
    assert agent_items(client, world)["items"] == []
    r = put(client, h, aid, courts[2], 20).json()                                      # nova tentativa explícita
    assert r["state"] == "pending" and r["version"] == 2 and r["error"] is None
    assert agent_items(client, world)["items"][0]["version"] == 2


def test_agent_offline_keeps_request_and_recovers(client, world, H):
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    db = SessionLocal()
    ag = db.query(ArenaAgent).filter_by(arena_id=aid).one()
    ag.last_heartbeat_at = utcnow() - timedelta(hours=2)
    db.commit()
    db.close()
    d = put(client, h, aid, courts[2], 30).json()
    assert d["state"] == "pending" and d["agent"] == "offline" and d["waitingForAgent"] is True and d["appliedS"] is None
    # volta a conectar: entrega, aplica e confirma
    assert agent_items(client, world)["items"][0]["seconds"] == 30
    assert result(client, world, "A_02", 1, 30, True, observed=30).status_code == 200
    d = getd(client, h, aid, courts[2]).json()
    assert d["state"] == "applied" and d["waitingForAgent"] is False


def test_state_persists_across_new_sessions_and_clients(client, world, H):
    _, courts = link(client, world)
    put(client, H("a_admin_arena"), world.A.id, courts[2], 20)
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as fresh:                                                      # novo processo de aplicação (reinício)
        h = H("a_admin_arena")
        d = getd(fresh, h, world.A.id, courts[2]).json()
        assert (d["seconds"], d["state"], d["version"]) == (20, "pending", 1)


def test_agent_isolation_between_arenas(client, world, H):
    link(client, world, "A")
    _, cb = link(client, world, "B")
    ca = client.get(f"/api/arena/{world.A.id}/courts", headers=H("a_admin_arena")).json()
    put(client, H("a_admin_arena"), world.A.id, ca[1]["id"], 20)
    assert agent_items(client, world, "B")["items"] == []                              # agente B não vê pedido da arena A
    assert result(client, world, "A_02", 1, 20, True, observed=20, tag="B").status_code == 404
    assert getd(client, H("a_admin_arena"), world.A.id, ca[1]["id"]).json()["state"] == "pending"
    assert client.get(REMOTE + "/replay-duration").status_code == 401                  # sem credencial
