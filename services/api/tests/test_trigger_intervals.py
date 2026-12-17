"""Intervalo mínimo entre acionamentos (0–30 s, por quadra): Portal (RBAC/validação/concorrência) e contrato do agente (recibo por valor lido)."""
import pytest

from app.db import SessionLocal
from app.models import AuditLog, Court, CourtTriggerInterval, ReplayEvent
from tests.test_agent_sync import BASE as AGENT, ah

PL = "/api/platform"


@pytest.fixture
def rig(client, world, H, tmp_path, monkeypatch):
    from ad_rig import make_rig
    return make_rig(client, world, H, tmp_path, monkeypatch)


def put(rig, court, seconds, **kw):
    return rig.client.put(f"{PL}/courts/{court}/trigger-interval", headers=rig.root, json={"seconds": seconds, **kw})


def lst(rig, arena=None):
    return rig.client.get(f"{PL}/arenas/{arena or rig.A}/trigger-intervals", headers=rig.root)


def pending(rig):
    return rig.client.get(f"{AGENT}/remote/trigger-interval", headers=ah(rig.world, "A")).json()


def result(rig, key, **b):
    return rig.client.post(f"{AGENT}/remote/trigger-interval/{key}/result", headers=ah(rig.world, "A"), json=b)


def test_initial_state_is_unverified_with_default_5_informative_and_no_fake_value(rig):
    rows = lst(rig).json()
    assert len(rows) == 2 and all(r["state"] == "unverified" and r["seconds"] is None and r["defaultS"] == 5 and r["min"] == 0 and r["max"] == 30 for r in rows)


def test_set_flow_pending_delivered_applied_only_with_read_back_value(rig):
    c1, c2 = rig.courts
    r = put(rig, c1, 5, expectedVersion=0)
    assert r.status_code == 200 and r.json()["state"] == "pending" and r.json()["version"] == 1
    assert [x["state"] for x in lst(rig).json()] == ["pending", "unverified"]                 # Q02 independente
    o = pending(rig)
    assert o["items"] == [{"courtKey": "QUADRA_01", "version": 1, "seconds": 5}]
    assert lst(rig).json()[0]["state"] == "delivered"
    assert pending(rig)["items"][0]["seconds"] == 5                                            # reentregue até confirmar
    assert result(rig, "QUADRA_01", version=1, requestedS=5, ok=True).status_code == 422       # sem leitura de volta
    assert result(rig, "QUADRA_01", version=1, requestedS=5, ok=True, observedS=6).status_code == 422
    assert lst(rig).json()[0]["state"] == "delivered"
    r = result(rig, "QUADRA_01", version=1, requestedS=5, ok=True, observedS=5)
    assert r.status_code == 200 and r.json()["status"] == "applied"
    row = lst(rig).json()[0]
    assert row["state"] == "applied" and row["appliedS"] == 5 and row["seconds"] == 5 and pending(rig)["items"] == []
    assert result(rig, "QUADRA_01", version=1, requestedS=5, ok=True, observedS=5).json()["duplicate"] is True


@pytest.mark.parametrize("v", [-1, 31, 100, 1.5, "5", None, True, 5.0])
def test_values_outside_0_30_or_non_integer_are_rejected(rig, v):
    assert put(rig, rig.courts[0], v).status_code == 422


def test_zero_disables_and_is_a_valid_request(rig):
    r = put(rig, rig.courts[0], 0)
    assert r.status_code == 200 and r.json()["seconds"] == 0
    assert pending(rig)["items"][0]["seconds"] == 0
    assert put(rig, rig.courts[0], 30).status_code == 200


def test_stale_result_is_ignored_when_a_newer_order_exists(rig):
    c1 = rig.courts[0]
    put(rig, c1, 5)
    pending(rig)
    put(rig, c1, 8)
    r = result(rig, "QUADRA_01", version=1, requestedS=5, ok=True, observedS=5)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_version"
    assert lst(rig).json()[0]["state"] == "pending" and lst(rig).json()[0]["seconds"] == 8
    assert result(rig, "QUADRA_01", version=2, requestedS=5, ok=True, observedS=5).status_code == 422       # valor ≠ pedido da versão


def test_optimistic_concurrency_and_idempotent_repeat(rig):
    c1 = rig.courts[0]
    assert put(rig, c1, 7, expectedVersion=0).status_code == 200
    r = put(rig, c1, 9, expectedVersion=0)
    assert r.status_code == 409 and r.json()["detail"]["currentVersion"] == 1
    again = put(rig, c1, 7, expectedVersion=1)
    assert again.status_code == 200 and again.json().get("unchanged") is True and again.json()["version"] == 1


def test_failure_report_and_retry_after_failure(rig):
    c1 = rig.courts[0]
    put(rig, c1, 4)
    pending(rig)
    r = result(rig, "QUADRA_01", version=1, requestedS=4, ok=False, error="falha ao ler rtsp://user:abc123@10.0.0.5/stream")
    assert r.json()["status"] == "failed"
    row = lst(rig).json()[0]
    assert row["state"] == "failed" and "abc123" not in (row["error"] or "")
    assert put(rig, c1, 4).json()["state"] == "pending"                                          # nova tentativa abre nova versão


def test_observation_does_not_create_orders_or_confirm_and_detects_drift(rig):
    r = rig.client.post(f"{AGENT}/remote/trigger-interval/observed", headers=ah(rig.world, "A"),
                        json={"items": [{"courtKey": "QUADRA_01", "observedS": 5}, {"courtKey": "QUADRA_02", "observedS": 40}, {"courtKey": "QUADRA_09", "observedS": 5}]})
    assert r.json()["accepted"] == ["QUADRA_01"] and len(r.json()["ignored"]) == 2
    row = lst(rig).json()[0]
    assert row["state"] == "observed" and row["seconds"] == 5 and row["observedS"] == 5 and pending(rig)["items"] == []
    put(rig, rig.courts[0], 6)
    pending(rig)
    result(rig, "QUADRA_01", version=1, requestedS=6, ok=True, observedS=6)
    rig.client.post(f"{AGENT}/remote/trigger-interval/observed", headers=ah(rig.world, "A"), json={"items": [{"courtKey": "QUADRA_01", "observedS": 2}]})
    assert lst(rig).json()[0]["drift"] is True                                                    # alguém mexeu direto no arquivo do leitor


def test_rbac_only_global_platform_and_isolation_between_arenas(rig, world, H):
    c1 = rig.courts[0]
    for who in ("a_user", "a_admin_arena", "a_op_arena", "b_admin_arena"):
        r = rig.client.put(f"{PL}/courts/{c1}/trigger-interval", headers=H(who), json={"seconds": 3})
        assert r.status_code in (401, 403), who
        assert rig.client.get(f"{PL}/arenas/{rig.A}/trigger-intervals", headers=H(who)).status_code in (401, 403), who
    assert rig.client.put(f"{PL}/courts/{c1}/trigger-interval", json={"seconds": 3}).status_code in (401, 403)
    rb = lst(rig, world.B.id).json()
    assert rb and all(r["courtId"] not in rig.courts and not r["linked"] and r["state"] == "unverified" for r in rb)       # arena B: só as suas, sem vínculo
    assert put(rig, "nao-existe", 3).status_code == 404
    # agente da arena B não enxerga nem confirma pedidos da arena A
    put(rig, c1, 3)
    hb = ah(world, "B")
    assert rig.client.get(f"{AGENT}/remote/trigger-interval", headers=hb).status_code in (200, 404, 409) 
    body = rig.client.get(f"{AGENT}/remote/trigger-interval", headers=hb)
    if body.status_code == 200:
        assert body.json()["items"] == []
    assert rig.client.post(f"{AGENT}/remote/trigger-interval/QUADRA_01/result", headers=hb, json={"version": 1, "requestedS": 3, "ok": True, "observedS": 3}).status_code in (404, 409)
    assert lst(rig).json()[0]["state"] == "pending"


def test_unlinked_or_inactive_court_cannot_be_ordered_and_extra_fields_rejected(rig):
    db = SessionLocal()
    c = db.get(Court, rig.courts[1])
    c.status = "maintenance" if hasattr(c, "status") else c.status
    db.commit()
    db.close()
    assert put(rig, rig.courts[1], 3).status_code == 409
    assert rig.client.put(f"{PL}/courts/{rig.courts[0]}/trigger-interval", headers=rig.root, json={"seconds": 3, "x": 1}).status_code == 422


def test_audit_and_no_replay_duration_or_video_side_effects(rig):
    db = SessionLocal()
    n_ev, n_au = db.query(ReplayEvent).count(), db.query(AuditLog).count()
    db.close()
    put(rig, rig.courts[0], 12)
    db = SessionLocal()
    assert db.query(ReplayEvent).count() == n_ev
    assert db.query(AuditLog).filter_by(action="court.trigger_interval.set").count() == 1 and db.query(AuditLog).count() > n_au
    assert db.query(CourtTriggerInterval).count() == 1
    db.close()
