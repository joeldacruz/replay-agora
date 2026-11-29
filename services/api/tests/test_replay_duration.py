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


def test_nothing_is_presumed_before_the_engine_value_is_read(client, world, H):
    _, courts = link(client, world)
    d = getd(client, H("a_admin_arena"), world.A.id, courts[1]).json()
    assert (d["seconds"], d["state"], d["source"], d["configured"], d["version"], d["appliedS"]) == (None, "unverified", "none", False, 0, None)
    assert d["defaultS"] == 15 and d["options"] == [10, 15, 20, 30] and d["linked"] is True      # 15 só como padrão do produto, não como valor atual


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
    assert (by[1]["seconds"], by[1]["state"]) == (None, "unverified") and (by[2]["seconds"], by[2]["state"]) == (20, "pending")
    assert client.get(f"/api/arena/{aid}/replay-durations", headers=H("a_op_arena")).json()["canEdit"] is False
    db = SessionLocal()
    rows = db.query(AuditLog).filter_by(action="court.replay_duration.set").all()
    assert len(rows) == 1 and rows[0].resource_id == courts[2] and rows[0].arena_id == aid and rows[0].actor_id == world.uid["a_admin"]
    assert '"requested": 20' in rows[0].changed_fields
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


# ---------------------------------------------------------------- modelagem corrigida: desacoplamento de court_settings.pre_s/post_s
def observed(client, world, items, tag="A"):
    return client.post(REMOTE + "/replay-duration/observed", headers=ah(world, tag), json={"items": items})


def settings_of(courts):
    db = SessionLocal()
    try:
        return {n: (cs.pre_s, cs.post_s, cs.row_version, cs.server_id) for n, cid in courts.items() for cs in [db.get(CourtSetting, cid)]}
    finally:
        db.close()


def seed_portal_dev_values(courts):
    """Q1: pre=20/post=0; Q2: pre=15/post=5 (valores do Portal Dev no stage)."""
    db = SessionLocal()
    for n, (pre, post) in {1: (20.0, 0.0), 2: (15.0, 5.0)}.items():
        cs = db.get(CourtSetting, courts[n])
        cs.pre_s, cs.post_s = pre, post
    db.commit()
    db.close()


def test_gestao_never_touches_portal_dev_pre_post_or_row_version(client, world, H):
    _, courts = link(client, world)
    seed_portal_dev_values(courts)
    before = settings_of(courts)
    h, aid = H("a_admin_arena"), world.A.id
    for cid, secs in ((courts[1], 15), (courts[2], 20), (courts[1], 30), (courts[2], 10)):
        assert put(client, h, aid, cid, secs).status_code == 200
    assert settings_of(courts) == before                                # pre_s, post_s, row_version e servidor intactos
    db = SessionLocal()
    snap = __import__("app.remote_config", fromlist=["x"]).build_snapshot(db, db.get(LocalServer, link_srv(db, courts)))
    rep = {c["label"]: c["replay"] for c in snap["courts"]}
    assert {(r["preS"], r["postS"]) for r in rep.values()} == {(20.0, 0.0), (15.0, 5.0)}      # snapshot do Portal Dev inalterado
    db.close()


def link_srv(db, courts):
    return db.get(CourtSetting, courts[1]).server_id


def test_portal_dev_update_does_not_overwrite_or_revert_duration(client, world, H):
    _, courts = link(client, world)
    seed_portal_dev_values(courts)
    h, aid = H("a_admin_arena"), world.A.id
    put(client, h, aid, courts[2], 30)
    agent_items(client, world)
    assert result(client, world, "A_02", 1, 30, True, observed=30).status_code == 200
    root = H("root")
    cs = settings_of(courts)[2]
    r = client.put(f"/api/platform/courts/{courts[2]}/settings", headers=root,
                   json={"expectedVersion": cs[2], "serverId": cs[3], "preS": 25, "postS": 3})
    assert r.status_code == 200, r.text
    d = getd(client, h, aid, courts[2]).json()
    assert (d["state"], d["seconds"], d["appliedS"], d["version"]) == ("applied", 30, 30, 1)      # Portal Dev não reverte
    assert agent_items(client, world)["items"] == []                                               # nem gera ordem nova
    db = SessionLocal()
    assert (db.get(CourtSetting, courts[2]).pre_s, db.get(CourtSetting, courts[2]).post_s) == (25.0, 3.0)   # e a Gestão não desfaz o Portal Dev
    db.close()
    # nova alteração na Gestão depois do Portal Dev continua sem mexer em pre/post
    put(client, h, aid, courts[2], 20)
    db = SessionLocal()
    assert (db.get(CourtSetting, courts[2]).pre_s, db.get(CourtSetting, courts[2]).post_s) == (25.0, 3.0)
    db.close()


def test_initial_reconciliation_reads_engine_without_creating_orders(client, world, H):
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    r = observed(client, world, [{"courtKey": "A_01", "observedS": 15}, {"courtKey": "A_02", "observedS": 20}])
    assert r.status_code == 200 and r.json()["accepted"] == ["A_01", "A_02"]
    d1, d2 = getd(client, h, aid, courts[1]).json(), getd(client, h, aid, courts[2]).json()
    assert (d1["state"], d1["seconds"], d1["observedS"], d1["source"]) == ("observed", 15, 15, "observed")
    assert (d2["state"], d2["seconds"], d2["configured"], d2["appliedS"], d2["version"]) == ("observed", 20, False, None, 0)
    assert agent_items(client, world)["items"] == []                    # leitura não vira ordem
    # primeira alteração vinda da Gestão parte da versão 0 da observação
    assert put(client, h, aid, courts[2], 30, expectedVersion=0).json()["version"] == 1
    assert getd(client, h, aid, courts[2]).json()["observedS"] == 20    # observação preservada até o agente confirmar
    # observar o MESMO valor pedido não confirma nada: só o resultado do agente aplica
    observed(client, world, [{"courtKey": "A_02", "observedS": 30}])
    d = getd(client, h, aid, courts[2]).json()
    assert d["state"] == "pending" and d["appliedS"] is None
    agent_items(client, world)
    assert result(client, world, "A_02", 1, 30, True, observed=30).json()["status"] == "applied"


def test_drift_is_flagged_and_does_not_change_state(client, world, H):
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    put(client, h, aid, courts[1], 20)
    agent_items(client, world)
    result(client, world, "A_01", 1, 20, True, observed=20)
    assert getd(client, h, aid, courts[1]).json()["drift"] is False
    observed(client, world, [{"courtKey": "A_01", "observedS": 15}])      # alguém mexeu no motor localmente
    d = getd(client, h, aid, courts[1]).json()
    assert d["drift"] is True and d["state"] == "applied" and d["appliedS"] == 20 and d["observedS"] == 15


def test_observation_validation_and_isolation(client, world, H):
    _, ca = link(client, world, "A")
    _, cb = link(client, world, "B")
    r = observed(client, world, [{"courtKey": "A_01", "observedS": 17}, {"courtKey": "B_01", "observedS": 20}, {"courtKey": "X_99", "observedS": 20}])
    assert r.json()["accepted"] == [] and len(r.json()["ignored"]) == 3
    for bad in ({"courtKey": "A_01", "observedS": "20"}, {"courtKey": "A_01", "observedS": 20.0}, {"courtKey": "A_01", "observedS": True},
                {"courtKey": "A_01", "observedS": 20, "cmd": "x"}):
        assert observed(client, world, [bad]).status_code == 422
    assert observed(client, world, [{"courtKey": "A_01", "observedS": 20}] * 9).status_code == 422
    assert observed(client, world, [{"courtKey": "A_01", "observedS": 20}], tag="B").json()["accepted"] == []   # agente B não observa quadra da A
    assert client.post(REMOTE + "/replay-duration/observed", json={"items": []}).status_code == 401
    assert getd(client, H("a_admin_arena"), world.A.id, ca[1]).json()["state"] == "unverified"
    assert getd(client, H("b_admin_arena"), world.B.id, cb[1]).json()["state"] == "unverified"


def test_courts_are_isolated_from_each_other_in_orders_and_observation(client, world, H):
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    observed(client, world, [{"courtKey": "A_01", "observedS": 15}, {"courtKey": "A_02", "observedS": 20}])
    put(client, h, aid, courts[2], 30)
    agent_items(client, world)
    result(client, world, "A_02", 1, 30, True, observed=30)
    d1 = getd(client, h, aid, courts[1]).json()
    assert (d1["state"], d1["seconds"], d1["version"]) == ("observed", 15, 0)
    db = SessionLocal()
    assert db.query(CourtReplayDuration).filter_by(court_id=courts[1]).one().requested_s is None
    db.close()


def test_concurrent_changes_never_reuse_a_version(client, world, H):
    from app import replay_duration as rdmod
    from fastapi import HTTPException
    _, courts = link(client, world)
    observed(client, world, [{"courtKey": "A_01", "observedS": 15}])
    s1, s2 = SessionLocal(), SessionLocal()
    try:
        c1, c2 = s1.get(Court, courts[1]), s2.get(Court, courts[1])
        stale = s2.get(CourtReplayDuration, courts[1])            # s2 leu a linha (versão 0) ANTES do commit de s1
        assert stale.version == 0
        rdmod.request_change(s1, c1, 20, "u1")
        s1.commit()
        try:
            rdmod.request_change(s2, c2, 30, "u2")                # compare-and-swap na versão 0 já superada
            raise AssertionError("deveria conflitar")
        except HTTPException as e:
            assert e.status_code == 409 and e.detail["code"] == "version_conflict"
    finally:
        s1.close()
        s2.close()
    db = SessionLocal()
    row = db.get(CourtReplayDuration, courts[1])
    assert (row.version, row.requested_s) == (1, 20)
    db.close()


def test_threads_racing_on_the_same_court_produce_distinct_versions(client, world, H):
    import threading
    _, courts = link(client, world)
    h, aid = H("a_admin_arena"), world.A.id
    codes = []

    def go(sec):
        codes.append(put(client, h, aid, courts[1], sec).status_code)
    ts = [threading.Thread(target=go, args=(s,)) for s in (10, 20, 30, 15)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(codes) <= {200, 409} and 200 in codes
    db = SessionLocal()
    row = db.get(CourtReplayDuration, courts[1])
    assert row.version == codes.count(200) and row.state == "pending" and row.requested_s in (10, 15, 20, 30)
    db.close()


def test_order_is_not_delivered_if_court_moved_to_another_server(client, world, H):
    _, courts = link(client, world)
    put(client, H("a_admin_arena"), world.A.id, courts[2], 30)
    db = SessionLocal()
    other = LocalServer(arena_id=world.A.id, name="srv-outro")
    db.add(other)
    db.flush()
    db.get(CourtSetting, courts[2]).server_id = other.id               # Portal Dev move a quadra
    db.commit()
    db.close()
    assert agent_items(client, world)["items"] == []
    assert result(client, world, "A_02", 1, 30, True, observed=30).status_code == 404
    assert getd(client, H("a_admin_arena"), world.A.id, courts[2]).json()["state"] == "pending"


def test_dry_run_query_has_no_side_effects_and_normal_poll_marks_liveness(client, world, H):
    srv, courts = link(client, world)
    put(client, H("a_admin_arena"), world.A.id, courts[2], 30)
    r = client.get(REMOTE + "/replay-duration?dryRun=true", headers=ah(world, "A"))
    assert r.json()["items"] == [{"courtKey": "A_02", "version": 1, "seconds": 30}]
    d = getd(client, H("a_admin_arena"), world.A.id, courts[2]).json()
    assert (d["state"], d["sync"], d["waitingForAgent"]) == ("pending", "never", True)
    agent_items(client, world)
    d = getd(client, H("a_admin_arena"), world.A.id, courts[2]).json()
    assert (d["state"], d["sync"], d["waitingForAgent"]) == ("delivered", "online", False)
