"""Duração do replay do MOTOR LEGADO por quadra: opções 10/15/20/21/30 (REPLAY_DURATION_OPTIONS). Não é a janela pré/pós do AgentService."""
import pytest

from app import replay_duration as rd
from app.db import SessionLocal
from app.models import REPLAY_DURATION_OPTIONS, Court, CourtSetting
from tests.test_agent_sync import BASE as AGENT, ah


@pytest.fixture
def rig(client, world, H, tmp_path, monkeypatch):
    from ad_rig import make_rig
    r = make_rig(client, world, H, tmp_path, monkeypatch)
    r.adm = H("a_admin_arena")
    return r


def put(rig, court, seconds, **kw):
    return rig.client.put(f"/api/arena/{rig.A}/courts/{court}/replay-duration", headers=rig.adm, json={"seconds": seconds, **kw})


def key_of(court_id):
    db = SessionLocal()
    k = db.get(Court, court_id).local_court_key
    db.close()
    return k


def test_options_constant_and_generated_messages():
    assert REPLAY_DURATION_OPTIONS == (10, 15, 20, 21, 30)
    assert rd.options_text() == "10, 15, 20, 21 ou 30" and rd.options_text("/", "/") == "10/15/20/21/30"
    assert all(rd.valid_seconds(v) for v in (10, 15, 20, 21, 30))
    assert not any(rd.valid_seconds(v) for v in (0, 9, 11, 16, 22, 25, 29, 31, 60, 21.0, "21", True, None))


@pytest.mark.parametrize("v", [10, 15, 20, 21, 30])
def test_every_allowed_option_can_be_requested_and_is_listed(rig, v):
    c = rig.courts[0]
    r = put(rig, c, v)
    assert r.status_code == 200, r.text
    d = rig.client.get(f"/api/arena/{rig.A}/courts/{c}/replay-duration", headers=rig.adm).json()
    assert d["options"] == [10, 15, 20, 21, 30]
    assert d["seconds"] == v and d["state"] in ("pending", "delivered") and d["defaultS"] == 15      # padrão informativo continua 15


@pytest.mark.parametrize("v", [0, 9, 22, 25, 31, -21, 2100])
def test_values_outside_the_options_are_rejected_with_message_listing_21(rig, v):
    r = put(rig, rig.courts[0], v)
    assert r.status_code == 422
    det = r.json()["detail"]
    assert det["code"] == "invalid_duration" and "10, 15, 20, 21 ou 30" in det["message"] and det["options"] == [10, 15, 20, 21, 30]


@pytest.mark.parametrize("v", ["21", 21.5, True, None])
def test_non_integer_types_are_rejected(rig, v):
    assert put(rig, rig.courts[0], v).status_code == 422


def test_21_seconds_full_cycle_applied_only_with_value_read_back_from_the_engine(rig):
    c = rig.courts[0]; k = key_of(c); h = ah(rig.world, "A")
    assert put(rig, c, 21).status_code == 200
    items = rig.client.get(f"{AGENT}/remote/replay-duration", headers=h).json()["items"]
    it = next(i for i in items if i["courtKey"] == k)
    assert it["seconds"] == 21
    bad = rig.client.post(f"{AGENT}/remote/replay-duration/{k}/result", headers=h, json={"version": it["version"], "requestedS": 21, "ok": True, "observedS": 20})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "unconfirmed"                      # valor lido ≠ pedido: não aplica
    ok = rig.client.post(f"{AGENT}/remote/replay-duration/{k}/result", headers=h, json={"version": it["version"], "requestedS": 21, "ok": True, "observedS": 21})
    assert ok.status_code == 200 and ok.json()["status"] == "applied"
    d = rig.client.get(f"/api/arena/{rig.A}/courts/{c}/replay-duration", headers=rig.adm).json()
    assert d["state"] == "applied" and d["appliedS"] == 21


def test_agent_observation_recognises_21_and_ignores_unknown_values_preserving_other_options(rig):
    h = ah(rig.world, "A"); k1, k2 = key_of(rig.courts[0]), key_of(rig.courts[1])
    r = rig.client.post(f"{AGENT}/remote/replay-duration/observed", headers=h, json={"items": [{"courtKey": k1, "observedS": 21}, {"courtKey": k2, "observedS": 22}]})
    assert r.status_code == 200
    out = r.json()
    assert out["accepted"] == [k1]
    assert out["ignored"] == [{"courtKey": k2, "reason": "valor fora das opções 10/15/20/21/30"}]
    for v in (10, 15, 20, 30):                                                                           # demais opções seguem reconhecidas
        assert rig.client.post(f"{AGENT}/remote/replay-duration/observed", headers=h, json={"items": [{"courtKey": k1, "observedS": v}]}).json()["accepted"] == [k1]


def test_duration_options_never_touch_the_agent_service_window(rig):
    """Duração do motor legado (court_replay_durations) × janela pré/pós do AgentService (court_settings.pre_s/post_s): independentes."""
    db = SessionLocal()
    before = {s.court_id: (s.pre_s, s.post_s) for s in db.query(CourtSetting).all()}
    db.close()
    assert put(rig, rig.courts[0], 21).status_code == 200
    db = SessionLocal()
    after = {s.court_id: (s.pre_s, s.post_s) for s in db.query(CourtSetting).all()}
    db.close()
    assert before == after


def test_arena_operator_cannot_change_but_can_read_options(rig, H):
    c = rig.courts[0]
    assert rig.client.put(f"/api/arena/{rig.A}/courts/{c}/replay-duration", headers=H("a_op_arena"), json={"seconds": 21}).status_code == 403
    assert rig.client.get(f"/api/arena/{rig.A}/courts/{c}/replay-duration", headers=H("a_op_arena")).json()["options"] == [10, 15, 20, 21, 30]
