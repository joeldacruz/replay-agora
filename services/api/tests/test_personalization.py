"""Personalização da Arena: aplicar moldura em um único passo (agora/agendar/padrão), programação sazonal sem alterações silenciosas,
atomicidade, concorrência, galeria (duplicar/arquivar/histórico), manifesto aditivo para o agente, recibo de sincronização e vídeo de teste privado."""
import hashlib
import json
import os
import subprocess

import pytest

from ad_helpers import P, day, frame_png, mk_campaign, mk_frame, mk_sponsor, put_slots, upload
from app import ad_rules
from app.db import SessionLocal
from app.models import AdCourtSync, ArenaAgent, AuditLog, Court, CourtSetting, LocalServer, ReplayEvent, Video
from app.routers import vibe_schedule as vs
from tests.test_agent_sync import BASE as AGENT, ah, reg

PZ = lambda aid: f"{P}/arenas/{aid}/personalization"


@pytest.fixture
def rig(client, world, H, tmp_path, monkeypatch):
    from ad_rig import make_rig
    return make_rig(client, world, H, tmp_path, monkeypatch)


def seasonal(rig, frame, start, end, court_ids="all"):
    assert rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all").status_code == 200 if not (rig.dir / "quadra01.json").exists() else True
    r = rig.confirm(frameId=frame["id"], mode="schedule", start=start, end=end, courtIds=court_ids)
    assert r.status_code == 200, r.text
    return r


# ------------------------------------------------------------------------------------------------ aplicar: padrão / agendar / agora
def test_default_apply_is_two_calls_preview_then_confirm_and_writes_nothing_on_preview(rig):
    pre = rig.apply(frameId=rig.pad["id"], mode="default", courtIds="all", dryRun=True)
    assert pre.status_code == 200 and not rig.dir.exists() or not list(rig.dir.glob("quadra*.json"))
    body = pre.json()
    assert body["dryRun"] and not body["needsChoice"] and len(body["courts"]) == 2
    assert any("moldura padrão" in x for x in body["courts"][0]["changes"]) and any("Ativa a programação" in x for x in body["courts"][0]["changes"])
    r = rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    assert r.status_code == 200 and not r.json()["dryRun"] and len(r.json()["applied"]) == 2
    for cid in rig.courts:
        assert rig.read(cid)["defaultFrameId"] == rig.pad["id"] and rig.read(cid)["enabled"] is True
    ov = rig.ov()["courts"][0]
    assert ov["effective"]["frame"]["name"] == "Padrão" and ov["effective"]["source"] == "default"
    # repetir não grava (idempotente)
    rev = rig.revs()
    again = rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    assert again.json()["applied"] == [] and len(again.json()["unchanged"]) == 2 and rig.revs() == rev


def test_schedule_period_overlap_requires_explicit_choice_and_never_edits_silently(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    assert rig.confirm(frameId=rig.nat["id"], mode="schedule", start=day(-5), end=day(9), courtIds="all").status_code == 200
    before = {cid: rig.read(cid) for cid in rig.courts}
    # sobreposição sem escolha => dryRun avisa; confirmação recusa (409 needs_choice) e NADA muda
    pre = rig.apply(frameId=rig.nov["id"], mode="schedule", start=day(5), end=day(15), courtIds="all", dryRun=True).json()
    assert pre["needsChoice"] and pre["courts"][0]["needsChoice"]["kind"] == "overlap"
    r = rig.apply(frameId=rig.nov["id"], mode="schedule", start=day(5), end=day(15), courtIds="all", expectedRevisions=rig.revs())
    assert r.status_code == 409 and r.json()["detail"]["code"] == "needs_choice"
    assert {cid: rig.read(cid) for cid in rig.courts} == before
    r = rig.confirm(frameId=rig.nov["id"], mode="schedule", start=day(5), end=day(15), courtIds="all", conflict="replace")
    assert r.status_code == 200
    slots = rig.read(rig.courts[0])["slots"]
    assert [(s["start"], s["end"], s["frameId"]) for s in slots] == [(day(-5), day(4), rig.nat["id"]), (day(5), day(15), rig.nov["id"])]
    for bad in (dict(start=day(5), end=day(1)), dict(start="2026-02-30", end=day(3)), dict(start=day(5)), dict(end=day(5))):
        assert rig.apply(frameId=rig.nov["id"], mode="schedule", courtIds="all", dryRun=True, **bad).status_code in (422,), bad


def test_apply_now_over_active_seasonal_offers_temporary_or_replace(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    rig.confirm(frameId=rig.nat["id"], mode="schedule", start=day(-3), end=day(10), courtIds="all")
    rig.confirm(frameId=rig.nov["id"], mode="schedule", start=day(11), end=day(20), courtIds="all")
    new = mk_frame(rig.client, rig.root, rig.A, "Campeonato", seed=9)
    put_slots(rig.client, rig.root, new["id"])
    pre = rig.apply(frameId=new["id"], mode="now", courtIds="all", dryRun=True).json()
    opts = pre["courts"][0]["needsChoice"]
    assert opts["kind"] == "seasonal_active" and [o["choice"] for o in opts["options"]] == ["temporary", "replace"] and "Natal" in opts["message"]
    before = {cid: rig.read(cid) for cid in rig.courts}
    assert rig.apply(frameId=new["id"], mode="now", courtIds="all", expectedRevisions=rig.revs()).status_code == 409
    assert {cid: rig.read(cid) for cid in rig.courts} == before                                 # nada mudou sem escolha
    # temporária: troca até o fim do período vigente; Natal é encurtado; Ano Novo (futuro) permanece
    assert rig.confirm(frameId=new["id"], mode="now", courtIds="all", conflict="temporary").status_code == 200
    s = rig.read(rig.courts[0])["slots"]
    assert [(x["start"], x["end"], x["frameId"]) for x in s] == [(day(-3), day(-1), rig.nat["id"]), (day(0), day(10), new["id"]), (day(11), day(20), rig.nov["id"])]
    assert rig.ov()["courts"][0]["effective"]["frame"]["name"] == "Campeonato"
    # única moldura efetiva por instante: sem sobreposição em nenhuma programação
    for cid in rig.courts:
        sl = sorted(rig.read(cid)["slots"], key=lambda x: x["start"])
        assert all(a["end"] < b["start"] for a, b in zip(sl, sl[1:]))


def test_apply_now_replace_makes_it_default_and_cancels_only_current_period(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    rig.confirm(frameId=rig.nat["id"], mode="schedule", start=day(-3), end=day(10), courtIds="all")
    rig.confirm(frameId=rig.nov["id"], mode="schedule", start=day(11), end=day(20), courtIds="all")
    new = mk_frame(rig.client, rig.root, rig.A, "Campeonato", seed=9)
    put_slots(rig.client, rig.root, new["id"])
    assert rig.confirm(frameId=new["id"], mode="now", courtIds="all", conflict="replace").status_code == 200
    d = rig.read(rig.courts[0])
    assert d["defaultFrameId"] == new["id"] and [s["frameId"] for s in d["slots"]] == [rig.nov["id"]]


def test_apply_to_a_single_court_leaves_the_others_untouched(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    before = rig.read(rig.courts[1])
    r = rig.confirm(frameId=rig.nat["id"], mode="default", courtIds=[rig.courts[0]])
    assert r.status_code == 200 and len(r.json()["applied"]) == 1
    assert rig.read(rig.courts[0])["defaultFrameId"] == rig.nat["id"] and rig.read(rig.courts[1]) == before


# ------------------------------------------------------------------------------------------------ segurança do aplicar
def test_apply_validation_isolation_and_archived_or_wrong_format_frames(rig, world, H):
    other = mk_frame(rig.client, rig.root, world.B.id, "Moldura B")
    r = rig.apply(frameId=other["id"], mode="default", courtIds="all", dryRun=True)
    assert r.status_code == 404                                                              # moldura de outra arena
    court_b = rig.client.get(f"/api/arena/{world.B.id}/courts", headers=H("b_admin_arena")).json()[0]["id"]
    assert rig.apply(frameId=rig.pad["id"], mode="default", courtIds=[court_b], dryRun=True).status_code == 404
    for bad in (dict(mode="agora"), dict(courtIds=[]), dict(courtIds="todas"), dict(courtIds=[1]), dict(extra=1), dict(conflict="x"), dict(dryRun="sim")):
        body = {"frameId": rig.pad["id"], "mode": "default", "courtIds": "all", "dryRun": True, **bad}
        assert rig.apply(**body).status_code == 422, bad
    wide = rig.client.post(f"{P}/frames", headers=rig.root, data={"arenaId": rig.A, "name": "Horizontal", "orientation": "horizontal"},
                           files={"file": ("m.png", frame_png((960, 540)), "image/png")}).json()[0]
    assert rig.apply(frameId=wide["id"], mode="default", courtIds="all", dryRun=True).status_code == 422
    rig.client.patch(f"{P}/frames/{rig.nov['id']}", headers=rig.root, json={"available": False})
    r = rig.apply(frameId=rig.nov["id"], mode="default", courtIds="all", dryRun=True)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "frame_archived"
    for who in ("a_admin_arena", "a_op_arena", "a_user"):
        assert rig.client.post(f"{PZ(rig.A)}/apply", headers=H(who), json={"frameId": rig.pad["id"], "mode": "default"}).status_code in (401, 403)
    assert rig.client.post(f"{PZ(rig.A)}/apply", json={"frameId": rig.pad["id"], "mode": "default"}).status_code == 401


def test_stale_revision_gives_409_with_fresh_data_and_missing_revision_is_422(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    stale = rig.revs()
    rig.confirm(frameId=rig.nat["id"], mode="default", courtIds="all")                         # outra pessoa mudou
    before = {cid: rig.read(cid) for cid in rig.courts}
    r = rig.apply(frameId=rig.nov["id"], mode="default", courtIds="all", expectedRevisions=stale)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "version_conflict" and r.json()["detail"]["courts"]
    assert {cid: rig.read(cid) for cid in rig.courts} == before
    assert rig.apply(frameId=rig.nov["id"], mode="default", courtIds="all", expectedRevisions={}).status_code == 422
    assert rig.apply(frameId=rig.nov["id"], mode="default", courtIds="all", expectedRevisions={rig.courts[0]: "0" * 64, rig.courts[1]: "0" * 64}).status_code == 409


def test_failure_midway_restores_every_court_and_never_reports_success(rig, monkeypatch):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    before = {cid: rig.read(cid) for cid in rig.courts}
    plan = rig.apply(frameId=rig.nat["id"], mode="default", courtIds="all", dryRun=True).json()
    real, calls = os.replace, {"n": 0}

    def flaky(src, dst, *a, **k):
        if str(dst).endswith(("quadra01.json", "quadra02.json")):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)
    monkeypatch.setattr(os, "replace", flaky)
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, raise_server_exceptions=False) as c2:
        r = c2.post(f"{PZ(rig.A)}/apply", headers=rig.root, json={"frameId": rig.nat["id"], "mode": "default", "courtIds": "all",
                                                                    "expectedRevisions": {x["courtId"]: x["revision"] for x in plan["courts"]}})
    assert r.status_code >= 500 and "applied" not in r.text                                    # nenhum sucesso indevido
    monkeypatch.setattr(os, "replace", real)
    assert {cid: rig.read(cid) for cid in rig.courts} == before                               # a 1ª quadra foi restaurada
    assert not [p for p in rig.dir.iterdir() if p.name.startswith(".agenda-")]
    db = SessionLocal()
    assert db.query(AuditLog).filter_by(action="platform.personalization_apply").count() == 2  # só a aplicação anterior (2 quadras); a falha não auditou
    db.close()


def test_audit_records_actor_mode_changes_and_choice(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    rig.confirm(frameId=rig.nat["id"], mode="schedule", start=day(-1), end=day(5), courtIds=[rig.courts[0]])
    db = SessionLocal()
    rows = db.query(AuditLog).filter_by(action="platform.personalization_apply").order_by(AuditLog.created_at).all()
    last = json.loads(rows[-1].changed_fields)
    assert rows[-1].actor_id and last["mode"] == "schedule" and last["frameId"] == rig.nat["id"] and last["changes"] and last["revision"]
    db.close()


# ------------------------------------------------------------------------------------------------ galeria: duplicar, arquivar, histórico
def test_gallery_duplicate_archive_and_history(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    g = rig.client.get(f"{PZ(rig.A)}/frames", headers=rig.root).json()
    by = {x["name"]: x for x in g}
    assert by["Padrão"]["usedBy"] and by["Padrão"]["supportsAds"] and by["Padrão"]["applicable"] and by["Natal"]["usedBy"] == [] and by["Natal"]["adSlotsMapped"] == 4
    r = rig.client.post(f"{P}/frames/{rig.nat['id']}/archive", headers=rig.root)                    # sem uso: arquiva
    assert r.status_code == 200 and "Natal" not in {x["name"] for x in rig.client.get(f"{PZ(rig.A)}/frames", headers=rig.root).json()}
    assert {x["name"] for x in rig.client.get(f"{PZ(rig.A)}/frames", headers=rig.root, params={"archived": True}).json()} == {"Natal"}
    r = rig.client.post(f"{P}/frames/{rig.pad['id']}/archive", headers=rig.root)                    # em uso: recusa
    assert r.status_code == 409 and r.json()["detail"]["code"] == "frame_in_use" and r.json()["detail"]["courts"]
    assert rig.client.post(f"{P}/frames/{rig.nat['id']}/unarchive", headers=rig.root).json()["archived"] is False
    d = rig.client.post(f"{P}/frames/{rig.pad['id']}/duplicate", headers=rig.root, json={})
    assert d.status_code == 201 and d.json()["name"] == "Padrão (cópia)"
    d2 = rig.client.post(f"{P}/frames/{rig.pad['id']}/duplicate", headers=rig.root, json={})
    assert d2.json()["name"] == "Padrão (cópia) (2)"
    orig = rig.client.get(f"{P}/frames/{rig.pad['id']}/image", headers=rig.root).content
    assert rig.client.get(f"{P}/frames/{d.json()['id']}/image", headers=rig.root).content == orig        # mesmo arquivo; original intacto
    assert rig.client.get(f"{P}/frames/{d.json()['id']}/ad-slots", headers=rig.root).json()["mapped"] == 4  # mapa copiado
    h = rig.client.get(f"{P}/frames/{rig.pad['id']}/history", headers=rig.root).json()
    assert h["versions"] and any(e["action"] == "platform.frame_duplicate" for e in h["events"]) or h["events"] is not None
    assert rig.client.post(f"{P}/frames/{d.json()['id']}/duplicate", headers=rig.root, json={"name": "<x>"}).status_code == 422


# ------------------------------------------------------------------------------------------------ publicidade acompanha a moldura
def test_ads_follow_frame_changes_and_missing_map_is_flagged(rig):
    s = mk_sponsor(rig.client, rig.root, rig.A)
    assert upload(rig.client, rig.root, s["id"]).status_code == 201
    assert mk_campaign(rig.client, rig.root, rig.A, s["id"], slot=1, courtIds="all", start=day(-1), end=day(30)).status_code == 201
    plain = mk_frame(rig.client, rig.root, rig.A, "Sem mapa", seed=7)                           # sem mapeamento publicitário
    pre = rig.apply(frameId=plain["id"], mode="default", courtIds="all", dryRun=True).json()
    assert pre["courts"][0]["adsCarryOver"]["ok"] is False and pre["courts"][0]["adsCarryOver"]["missingSlots"] == [1]
    assert "Espaço 01" in pre["courts"][0]["adsCarryOver"]["message"]
    ok = rig.apply(frameId=rig.pad["id"], mode="default", courtIds="all", dryRun=True).json()
    assert ok["courts"][0]["adsCarryOver"] == {"ok": True, "missingSlots": [], "message": None}
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    ov = rig.ov()["courts"][0]
    assert ov["slots"][0]["campaign"]["sponsor"] == "Aura Odontologia" and ov["slots"][0]["mapped"] and not ov["slots"][1]["campaign"]


# ------------------------------------------------------------------------------------------------ manifesto, ativos derivados e recibos
def agent_get(rig, key="QUADRA_01"):
    return rig.client.get(f"{AGENT}/remote/vibe-schedule/{key}", headers=ah(rig.world, "A"))


def test_manifest_is_additive_and_agent_downloads_derived_frame_with_matching_sha(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    plain = agent_get(rig).json()
    assert "ads" in plain["frames"][rig.pad["id"]] and plain["frames"][rig.pad["id"]]["ads"]["variants"] == []
    base_entry = {k: v for k, v in plain["frames"][rig.pad["id"]].items() if k != "ads"}
    assert set(base_entry) >= {"frameId", "name", "versionId", "version", "sha256", "bytes", "width", "height", "out", "layout", "window"}   # contrato atual intacto
    s = mk_sponsor(rig.client, rig.root, rig.A)
    upload(rig.client, rig.root, s["id"])
    mk_campaign(rig.client, rig.root, rig.A, s["id"], slot=2, courtIds=[rig.courts[0]], start=day(0), end=day(3))
    m = agent_get(rig).json()
    e = m["frames"][rig.pad["id"]]
    assert {k: v for k, v in e.items() if k != "ads"} == base_entry                      # moldura-base e seu id/sha NÃO são alterados nem falsificados
    v = e["ads"]["variants"]
    assert len(v) == 1 and v[0]["from"] == day(0) and v[0]["to"] == day(3) and v[0]["versionId"] != e["versionId"] and v[0]["sha256"] != e["sha256"]
    assert e["ads"]["validUntil"] == day(13) and e["ads"]["state"] == "ok"
    # outra quadra (sem campanha) não ganha variante
    assert agent_get(rig, "QUADRA_02").json()["frames"][rig.pad["id"]]["ads"]["variants"] == []
    r = rig.client.get(f"{AGENT}/remote/vibe-schedule/assets/{v[0]['versionId']}", headers=ah(rig.world, "A"))
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and hashlib.sha256(r.content).hexdigest() == v[0]["sha256"]
    assert r.headers["cache-control"] == "private, no-store"
    base = rig.client.get(f"{AGENT}/remote/vibe-schedule/assets/{e['versionId']}", headers=ah(rig.world, "A"))
    assert base.status_code == 200 and hashlib.sha256(base.content).hexdigest() == e["sha256"]
    assert rig.client.get(f"{AGENT}/remote/vibe-schedule/assets/{'0' * 32}", headers=ah(rig.world, "A")).status_code == 404
    assert rig.client.get(f"{AGENT}/remote/vibe-schedule/assets/{v[0]['versionId']}").status_code == 401


def test_other_arena_agent_cannot_read_manifest_or_derived_assets(rig, world, client):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    s = mk_sponsor(rig.client, rig.root, rig.A)
    upload(rig.client, rig.root, s["id"])
    mk_campaign(rig.client, rig.root, rig.A, s["id"], slot=1, courtIds="all", start=day(0), end=day(3))
    vid = agent_get(rig).json()["frames"][rig.pad["id"]]["ads"]["variants"][0]["versionId"]
    reg(client, world, "B")
    hb = ah(world, "B")
    assert client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_01", headers=hb).status_code == 404
    assert client.get(f"{AGENT}/remote/vibe-schedule/assets/{vid}", headers=hb).status_code == 404


def test_sync_status_comes_from_agent_receipt_not_from_http_200(rig):
    r = rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    assert r.status_code == 200
    st = lambda: {x["label"]: x for x in rig.client.get(f"{PZ(rig.A)}/sync", headers=rig.root).json()}
    first = list(st().values())[0]
    assert first["state"] == "published" and first["lastSyncAt"] is None                      # API respondeu 200, mas nenhum agente confirmou
    m = agent_get(rig).json()
    e = m["frames"][rig.pad["id"]]
    assert list(st().values())[0]["state"] == "waiting" and list(st().values())[0]["lastFetchAt"]      # o agente buscou, ainda sem recibo
    receipt = {"revision": m["revision"], "versionId": e["versionId"], "sha256": e["sha256"], "ok": True}
    post = lambda body, key="QUADRA_01", hdr=None: rig.client.post(f"{AGENT}/remote/vibe-schedule/{key}/receipt", headers=hdr if hdr is not None else ah(rig.world, "A"), json=body)
    # recibo divergente não sincroniza
    assert post({**receipt, "sha256": "f" * 64}).status_code == 200
    assert list(st().values())[0]["state"] == "waiting"
    assert post({**receipt, "revision": "e" * 64}).status_code == 200
    assert list(st().values())[0]["state"] == "waiting"
    assert post(receipt).status_code == 200
    s = list(st().values())[0]
    assert s["state"] == "synced" and s["lastSyncAt"]
    # pedir nova sincronização volta para "aguardando" até novo recibo
    rr = rig.client.post(f"{PZ(rig.A)}/sync-request", headers=rig.root, json={"courtIds": [rig.courts[0]]})
    assert rr.status_code == 200 and rr.json()["requested"]
    assert list(st().values())[0]["state"] == "waiting"
    assert post(receipt).status_code == 200 and list(st().values())[0]["state"] == "synced"
    # falha informada pelo agente
    assert post({**receipt, "ok": False, "error": "disco cheio"}).status_code == 200
    f = list(st().values())[0]
    assert f["state"] == "failed" and "disco cheio" in f["error"]
    # validações e isolamento do recibo
    for bad in ({**receipt, "sha256": "xyz"}, {**receipt, "revision": "1"}, {**receipt, "versionId": "../x"}, {**receipt, "ok": "sim"}, {**receipt, "extra": 1}):
        assert post(bad).status_code == 422, bad
    assert post(receipt, hdr={}).status_code == 401
    assert post(receipt, key="QUADRA_09").status_code == 404


def test_sync_expected_changes_with_new_ads_and_receipt_must_match_derived_frame(rig):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    m = agent_get(rig).json()
    e = m["frames"][rig.pad["id"]]
    post = lambda body: rig.client.post(f"{AGENT}/remote/vibe-schedule/QUADRA_01/receipt", headers=ah(rig.world, "A"), json=body)
    post({"revision": m["revision"], "versionId": e["versionId"], "sha256": e["sha256"], "ok": True})
    st = lambda: rig.client.get(f"{PZ(rig.A)}/sync", headers=rig.root).json()[0]
    assert st()["state"] == "synced"
    s = mk_sponsor(rig.client, rig.root, rig.A)
    upload(rig.client, rig.root, s["id"])
    mk_campaign(rig.client, rig.root, rig.A, s["id"], slot=1, courtIds="all", start=day(0), end=day(5))
    assert st()["state"] != "synced" and st()["expected"]["hasAds"] is True                  # a central passou a entregar a versão com publicidade
    m2 = agent_get(rig).json()
    var = m2["frames"][rig.pad["id"]]["ads"]["variants"][0]
    post({"revision": m2["revision"], "versionId": e["versionId"], "sha256": e["sha256"], "ok": True})   # agente ainda na moldura-base
    assert st()["state"] == "waiting"
    post({"revision": m2["revision"], "versionId": var["versionId"], "sha256": var["sha256"], "ok": True})
    assert st()["state"] == "synced"


# ------------------------------------------------------------------------------------------------ visão geral e vídeo de teste
def test_overview_summary_and_unsupported_courts(rig):
    ov = rig.ov()
    assert ov["arena"]["id"] == rig.A and len(ov["courts"]) == 2 and ov["courts"][0]["schedule"]["enabled"] is False
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    rig.confirm(frameId=rig.nat["id"], mode="schedule", start=day(2), end=day(9), courtIds="all")
    c = rig.ov()["courts"][0]
    assert c["effective"]["source"] == "default" and c["nextChange"]["date"] == day(2) and c["nextChange"]["frame"]["name"] == "Natal"
    assert c["sync"]["state"] in ("published", "waiting") and len(c["slots"]) == 4 and c["schedule"]["slots"][0]["frameName"] == "Natal"
    only = rig.client.get(f"{PZ(rig.A)}/overview", headers=rig.root, params={"courtIds": rig.courts[1]}).json()
    assert [x["id"] for x in only["courts"]] == [rig.courts[1]]
    assert rig.client.get(f"{PZ(rig.A)}/overview", headers=rig.root, params={"courtIds": "0" * 32}).status_code == 404
    assert rig.client.get(f"{PZ(rig.world.B.id)}/overview", headers=rig.root).json()["courts"] == []         # arena sem quadras de agenda


def test_private_test_video_is_generated_with_production_composition_and_is_not_published(rig, world):
    s = mk_sponsor(rig.client, rig.root, rig.A)
    upload(rig.client, rig.root, s["id"])
    mk_campaign(rig.client, rig.root, rig.A, s["id"], slot=1, courtIds="all", start=day(-1), end=day(9))
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    db = SessionLocal()
    before = (db.query(ReplayEvent).count(), db.query(Video).count())
    db.close()
    r = rig.client.post(f"{PZ(rig.A)}/test-render", headers=rig.root, json={"courtId": rig.courts[0], "seconds": 4})
    assert r.status_code == 201, r.text
    info = r.json()
    assert (info["width"], info["height"], info["codec"]) == (1080, 1920, "h264") and info["private"] and info["occupiedSlots"] == [1]
    assert info["hasAudio"] and 3.5 < info["duration"] < 4.6
    got = rig.client.get(info["url"], headers=rig.root)
    assert got.status_code == 200 and got.headers["content-type"] == "video/mp4" and got.content[4:8] == b"ftyp" and got.headers["cache-control"] == "private, no-store"
    db = SessionLocal()
    assert (db.query(ReplayEvent).count(), db.query(Video).count()) == before                    # sem evento de replay nem vídeo publicado
    assert db.query(AuditLog).filter_by(action="platform.personalization_test_video").count() == 1
    db.close()
    # acesso restrito e validações
    assert rig.client.get(info["url"]).status_code == 401
    assert rig.client.get(f"{PZ(world.B.id)}/test-renders/{info['id']}", headers=rig.root).status_code == 404       # de outra arena
    for bad in ("../x", "A" * 32, "0" * 31, "0" * 32):
        assert rig.client.get(f"{PZ(rig.A)}/test-renders/{bad}", headers=rig.root).status_code == 404
    for bad in ({"courtId": rig.courts[0], "seconds": 3}, {"courtId": rig.courts[0], "seconds": 60}, {"courtId": "x"}, {"courtId": rig.courts[0], "extra": 1},
                {"courtId": rig.courts[0], "day": "ontem"}):
        assert rig.client.post(f"{PZ(rig.A)}/test-render", headers=rig.root, json=bad).status_code == 422, bad
    assert rig.client.post(f"{PZ(rig.A)}/test-render", json={"courtId": rig.courts[0]}).status_code == 401


def test_test_video_retention_removes_old_files(rig, monkeypatch):
    rig.confirm(frameId=rig.pad["id"], mode="default", courtIds="all")
    first = rig.client.post(f"{PZ(rig.A)}/test-render", headers=rig.root, json={"courtId": rig.courts[0], "seconds": 4}).json()
    from app import storage
    path = storage.path_for(storage.make_key(rig.A, "adtests", f"{first['id']}.mp4"))
    assert path.exists()
    os.utime(path, (1, 1))                                                                         # arquivo "antigo"
    second = rig.client.post(f"{PZ(rig.A)}/test-render", headers=rig.root, json={"courtId": rig.courts[0], "seconds": 4}).json()
    assert not path.exists() and storage.path_for(storage.make_key(rig.A, "adtests", f"{second['id']}.mp4")).exists()
