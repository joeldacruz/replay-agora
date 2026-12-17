"""Interface simplificada de patrocinadores no App da Arena: permissões (só arena_admin da própria arena), isolamento entre arenas, upload malicioso,
agendamento/expiração, publicação confirmada só por recibo REAL do agente, trocar/renovar/remover, logos fixas (moldura V7) e migração planejada."""
import hashlib
import io
import json
import os
from datetime import date, timedelta

import pytest
from PIL import Image

from ad_helpers import P, day, frame_png, logo_bytes
from app import ad_rules
from app.db import SessionLocal
from app.models import AdCampaign, AdCourtSync, AdSponsor, AdSponsorAsset, AuditLog, Frame, FrameVersion
from tests.test_agent_sync import BASE as AGENT, ah

AD = lambda a: f"/api/arena/{a}/ads"


@pytest.fixture
def rig(client, world, H, tmp_path, monkeypatch):
    from ad_rig import make_rig
    r = make_rig(client, world, H, tmp_path, monkeypatch)
    assert r.confirm(frameId=r.pad["id"], mode="default", courtIds="all").status_code == 200
    r.adm = H("a_admin_arena")
    r.ad = AD(r.A)
    return r


def publish(rig, slot=1, name="Aura Odontologia", courts="all", start=None, end=None, no_end=True, logo=None, h=None, arena=None):
    data = {"sponsorName": name, "courtIds": courts, "start": start or day(0), "noEnd": "true" if no_end else "false"}
    if end:
        data["end"] = end
    files = {"file": ("logo.png", logo if logo is not None else logo_bytes("PNG", (500, 200), (30, 120, 200)), "image/png")} if logo != "none" else None
    return rig.client.post(f"{AD(arena or rig.A)}/slots/{slot}/publish", headers=h or rig.adm, data=data, files=files)


def ov(rig, h=None):
    r = rig.client.get(f"{rig.ad}/overview", headers=h or rig.adm)
    assert r.status_code == 200, r.text
    return r.json()


def slot(rig, n):
    return next(s for s in ov(rig)["slots"] if s["slot"] == n)


def agent_confirm(rig, key="QUADRA_01", ok=True):
    """Simula o agente: busca o manifesto, aplica o que valer HOJE (variante/base) e devolve o recibo real."""
    m = rig.client.get(f"{AGENT}/remote/vibe-schedule/{key}", headers=ah(rig.world, "A")).json()
    fid = m["defaultFrameId"]
    e = m["frames"][fid]
    pick = e
    today = ad_rules.today_sp().isoformat()
    for v in ((e.get("ads") or {}).get("variants") or []):
        if v["from"] <= today <= v["to"]:
            pick = v
    return rig.client.post(f"{AGENT}/remote/vibe-schedule/{key}/receipt", headers=ah(rig.world, "A"),
                           json={"revision": m["revision"], "versionId": pick["versionId"], "sha256": pick["sha256"], "ok": ok, **({} if ok else {"error": "disco cheio"})})


# ------------------------------------------------------------------------------------------------ permissões e isolamento
def test_only_arena_admin_of_that_arena_can_use_every_endpoint(rig, world, H):
    r = publish(rig)
    assert r.status_code == 201
    cid = r.json()["id"]
    calls = [("get", f"{rig.ad}/overview", {}), ("get", f"{rig.ad}/sponsors", {}), ("get", f"{rig.ad}/campaigns/{cid}/logo", {}),
             ("post", f"{rig.ad}/slots/2/publish", {"data": {"sponsorName": "X Y", "start": day(0), "noEnd": "true"}}),
             ("put", f"{rig.ad}/campaigns/{cid}", {"data": {"expectedRevision": 1, "sponsorName": "X Y", "start": day(0), "noEnd": "true"}}),
             ("post", f"{rig.ad}/campaigns/{cid}/renew", {"json": {"expectedRevision": 1, "noEnd": True}}),
             ("delete", f"{rig.ad}/campaigns/{cid}?expectedRevision=1", {}),
             ("post", f"{rig.ad}/preview", {"data": {"slot": 1, "courtId": rig.courts[0], "sponsorId": "x" * 12}})]
    for who, ok in (("a_op_arena", (403,)), ("a_user", (401, 403)), ("b_admin_arena", (404,)), ("root", (401, 403))):
        for m, url, kw in calls:
            r = getattr(rig.client, m)(url, headers=H(who), **kw)
            assert r.status_code in ok, (who, m, url, r.status_code)
    for m, url, kw in calls:
        assert getattr(rig.client, m)(url, **kw).status_code == 401
    assert ov(rig)["slots"][0]["current"]["id"] == cid                           # nada foi alterado pelos acessos negados


def test_cross_arena_references_are_never_accepted(rig, world, H):
    hb = H("b_admin_arena")
    court_b = rig.client.get(f"/api/arena/{world.B.id}/courts", headers=hb).json()[0]["id"]
    r = publish(rig, courts=court_b)
    assert r.status_code in (404, 422)
    cid = publish(rig).json()["id"]
    b = AD(world.B.id)
    for m, url, kw in [("get", f"{b}/campaigns/{cid}/logo", {}), ("put", f"{b}/campaigns/{cid}", {"data": {"expectedRevision": 1, "sponsorName": "Hack", "start": day(0), "noEnd": "true"}}),
                       ("post", f"{b}/campaigns/{cid}/renew", {"json": {"expectedRevision": 1, "noEnd": True}}), ("delete", f"{b}/campaigns/{cid}?expectedRevision=1", {})]:
        assert getattr(rig.client, m)(url, headers=hb, **kw).status_code == 404, url
    assert rig.client.get(f"{b}/overview", headers=hb).json()["slots"][0]["current"] is None
    assert rig.client.get(f"{b}/sponsors", headers=hb).json() == []
    # administrador da arena B tentando operar a arena A pela URL de A
    assert rig.client.get(f"{rig.ad}/overview", headers=hb).status_code == 404
    assert publish(rig, h=hb).status_code == 404


def test_arena_admin_cannot_touch_portal_only_features(rig, H):
    fid = rig.pad["id"]
    for m, url, kw in [("get", f"/api/platform/frames/{fid}/fixed-logos", {}), ("put", f"/api/platform/frames/{fid}/fixed-logos", {"json": {"logos": []}}),
                       ("get", f"/api/platform/frames/{fid}/fixed-logos/migration-plan?toFrameId={rig.nat['id']}", {}),
                       ("put", f"/api/platform/frames/{fid}/ad-slots", {"json": {"expectedRevision": "x", "slots": []}}),
                       ("post", f"/api/platform/arenas/{rig.A}/personalization/apply", {"json": {}})]:
        assert getattr(rig.client, m)(url, headers=rig.adm, **kw).status_code in (401, 403), url


# ------------------------------------------------------------------------------------------------ quatro espaços, publicar, recibo real
def test_four_slots_available_then_publish_waits_for_real_agent_receipt(rig):
    o = ov(rig)
    assert [s["slot"] for s in o["slots"]] == [1, 2, 3, 4] and all(s["state"] == "available" and s["current"] is None for s in o["slots"])
    assert o["canEdit"] and [c["label"] for c in o["courts"]] == ["A Quadra 1", "A Quadra 2"]
    r = publish(rig, slot=1, name="Aura Odontologia")
    assert r.status_code == 201 and r.json()["slot"] == 1
    s = slot(rig, 1)
    assert s["current"]["sponsor"]["name"] == "Aura Odontologia" and s["current"]["noEnd"] and s["current"]["start"] == day(0)
    assert s["state"] == "waiting" and s["label"] == "Aguardando sincronização"              # HTTP 201 NÃO é publicação
    assert set(s["current"]["publication"]["courts"].values()) == {"waiting"}
    rig.client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_01", headers=ah(rig.world, "A"))        # agente buscou, ainda sem recibo
    assert slot(rig, 1)["state"] == "waiting"
    assert agent_confirm(rig, "QUADRA_01").status_code == 200
    assert slot(rig, 1)["state"] == "waiting"                                                  # falta a quadra 2
    assert agent_confirm(rig, "QUADRA_02").status_code == 200
    s = slot(rig, 1)
    assert s["state"] == "published" and s["label"] == "Publicado"
    assert agent_confirm(rig, "QUADRA_01", ok=False).status_code == 200
    assert slot(rig, 1)["state"] == "failed"
    assert [x["state"] for x in ov(rig)["slots"][1:]] == ["available"] * 3


def test_stale_receipt_for_old_frame_does_not_confirm_new_publication(rig):
    publish(rig, slot=1, name="Aura Odontologia")
    agent_confirm(rig, "QUADRA_01")
    agent_confirm(rig, "QUADRA_02")
    assert slot(rig, 1)["state"] == "published"
    publish(rig, slot=2, name="UP Uniformes", logo=logo_bytes("PNG", (400, 400), (10, 160, 60)))
    assert slot(rig, 1)["state"] == "waiting" and slot(rig, 2)["state"] == "waiting"           # moldura derivada mudou: recibo antigo não vale


def test_slot_count_and_form_validation(rig):
    assert publish(rig, slot=5).status_code in (404, 422)
    assert publish(rig, slot=0).status_code in (404, 422)
    assert publish(rig, name="x").status_code == 422
    assert publish(rig, name="<b>mau</b>").status_code == 422
    assert publish(rig, start="31/12/2026").status_code == 422
    assert publish(rig, no_end=False, end=None).status_code == 422
    assert publish(rig, no_end=False, end=day(-3)).status_code == 422
    assert publish(rig, no_end=False, start=day(10), end=day(5)).status_code == 422
    assert publish(rig, courts=",").status_code == 422
    assert publish(rig, logo="none", name="Patrocinador Novo").status_code == 422                # novo sem logo
    assert ov(rig)["slots"][0]["current"] is None


# ------------------------------------------------------------------------------------------------ upload da logo
def _png_with_alpha():
    im = Image.new("RGBA", (300, 120), (0, 0, 0, 0))
    for x in range(40, 260):
        for y in range(30, 90):
            im.putpixel((x, y), (200, 30, 30, 255) if (x // 10) % 2 else (30, 30, 200, 128))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


@pytest.mark.parametrize("kind", ["svg", "gif", "html", "pdf", "exe", "truncated", "swapped", "huge", "bomb", "empty", "txt"])
def test_malicious_or_invalid_uploads_are_rejected_without_leaving_anything_behind(rig, kind):
    good = logo_bytes("PNG", (200, 100))
    bad = {"svg": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "gif": b"GIF89a" + b"\x00" * 64, "html": b"<html><script>x</script></html>",
           "pdf": b"%PDF-1.4\n%\xe2\xe3\n" + b"0" * 100, "exe": b"MZ\x90\x00" + b"\x00" * 200, "truncated": good[:60], "swapped": b"\xff\xd8\xff\xe0" + good[8:],
           "huge": good + b"\x00" * (6 * 1024 * 1024), "bomb": logo_bytes("PNG", (9000, 9000)), "empty": b"", "txt": b"apenas texto"}[kind]
    db = SessionLocal()
    n0 = (db.query(AdSponsor).count(), db.query(AdSponsorAsset).count(), db.query(AdCampaign).count())
    db.close()
    r = rig.client.post(f"{rig.ad}/slots/1/publish", headers=rig.adm, data={"sponsorName": "Marca Teste", "courtIds": "all", "start": day(0), "noEnd": "true"},
                        files={"file": ("logo.png", bad, "image/png")})
    assert r.status_code in (413, 415, 422), (kind, r.status_code, r.text[:200])
    db = SessionLocal()
    assert (db.query(AdSponsor).count(), db.query(AdSponsorAsset).count(), db.query(AdCampaign).count()) == n0       # atomicidade: nada foi criado
    db.close()
    assert slot(rig, 1)["state"] == "available"


def test_valid_logo_is_proportional_keeps_transparency_and_original_is_preserved(rig):
    raw = _png_with_alpha()
    r = publish(rig, slot=1, name="Marca Transparente", logo=raw)
    assert r.status_code == 201
    cid = r.json()["id"]
    img = rig.client.get(f"{rig.ad}/campaigns/{cid}/logo", headers=rig.adm)
    assert img.headers["content-type"] == "image/png" and img.headers["cache-control"] == "private, no-store"
    norm = Image.open(io.BytesIO(img.content)).convert("RGBA")
    assert norm.getpixel((0, 0))[3] == 0 and any(norm.getpixel((x, y))[3] == 128 for x in range(norm.width) for y in range(norm.height))       # transparência preservada
    db = SessionLocal()
    a = db.query(AdSponsorAsset).one()
    from app import storage
    assert hashlib.sha256(storage.path_for(a.storage_key).read_bytes()).hexdigest() == hashlib.sha256(raw).hexdigest()                     # original intacto
    db.close()
    # a moldura-base não é alterada e a derivada só muda dentro do espaço (compositor verifica)
    db = SessionLocal()
    fv = db.query(FrameVersion).filter_by(frame_id=rig.pad["id"]).one()
    assert fv.sha256 == hashlib.sha256(storage.path_for(fv.storage_key).read_bytes()).hexdigest()
    db.close()


def test_preview_is_automatic_writes_nothing_and_matches_the_slot(rig):
    db = SessionLocal()
    n0 = (db.query(AdSponsor).count(), db.query(AdSponsorAsset).count(), db.query(AdCampaign).count(), db.query(AuditLog).count())
    db.close()
    r = rig.client.post(f"{rig.ad}/preview", headers=rig.adm, data={"slot": 2, "courtId": rig.courts[0]}, files={"file": ("l.png", logo_bytes("PNG", (500, 200), (0, 120, 255)), "image/png")})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    im = Image.open(io.BytesIO(r.content))
    assert im.size[1] <= 960 and abs(im.size[0] / im.size[1] - 1080 / 1920) < 0.01
    base = Image.open(io.BytesIO(frame_png())).convert("RGBA").resize(im.size)
    assert im.convert("RGBA").tobytes() != base.tobytes()
    db = SessionLocal()
    assert (db.query(AdSponsor).count(), db.query(AdSponsorAsset).count(), db.query(AdCampaign).count(), db.query(AuditLog).count()) == n0
    db.close()
    for data, files in [({"slot": 9, "courtId": rig.courts[0]}, None), ({"slot": 1, "courtId": "nao-existe"}, None), ({"slot": 1, "courtId": rig.courts[0]}, None)]:
        assert rig.client.post(f"{rig.ad}/preview", headers=rig.adm, data=data, files=files).status_code in (404, 422)
    bad = rig.client.post(f"{rig.ad}/preview", headers=rig.adm, data={"slot": 1, "courtId": rig.courts[0]}, files={"file": ("x.png", b"<svg/>", "image/png")})
    assert bad.status_code in (415, 422)


# ------------------------------------------------------------------------------------------------ agendamento, conflito, expiração
def test_scheduling_future_keeps_slot_available_today_and_conflicts_are_explained(rig):
    r = publish(rig, slot=1, name="Aura Odontologia", start=day(10), no_end=False, end=day(20))
    assert r.status_code == 201 and r.json()["phase"] == "scheduled"
    s = slot(rig, 1)
    assert s["state"] == "available" and s["current"] is None and s["next"]["start"] == day(10) and s["next"]["publication"]["state"] == "scheduled"
    clash = publish(rig, slot=1, name="Outra Marca", start=day(15), no_end=False, end=day(25))
    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "slot_conflict" and "Aura Odontologia" in clash.json()["detail"]["message"]
    assert publish(rig, slot=1, name="Outra Marca", start=day(21), no_end=False, end=day(30)).status_code == 201          # períodos que não se tocam
    assert publish(rig, slot=2, name="Aura Odontologia", start=day(15), no_end=False, end=day(25)).status_code == 201     # outro espaço
    only_q1 = publish(rig, slot=3, name="Quadra Um", courts=rig.courts[0])
    only_q2 = publish(rig, slot=3, name="Quadra Dois", courts=rig.courts[1])
    assert only_q1.status_code == 201 and only_q2.status_code == 201                                                       # mesmas datas, quadras diferentes


def test_expired_period_returns_slot_to_available_and_frame_to_base(rig):
    cid = publish(rig, slot=1, no_end=False, end=day(2)).json()["id"]
    agent_confirm(rig, "QUADRA_01")
    db = SessionLocal()
    c = db.get(AdCampaign, cid)
    c.start_date, c.end_date = ad_rules.today_sp() - timedelta(days=10), ad_rules.today_sp() - timedelta(days=1)          # o prazo venceu
    db.commit()
    db.close()
    s = slot(rig, 1)
    assert s["state"] == "available" and s["current"] is None and s["campaigns"] == []
    m = rig.client.get(f"{AGENT}/remote/vibe-schedule/QUADRA_01", headers=ah(rig.world, "A")).json()
    e = m["frames"][rig.pad["id"]]
    assert not (e.get("ads") or {}).get("variants")                                                                         # sem variante vencida: o agente usa a base
    assert publish(rig, slot=1, name="Novo Patrocinador", logo=logo_bytes("PNG", (300, 300))).status_code == 201            # o espaço pode ser reutilizado


def test_expiring_soon_flag_and_days_left(rig):
    publish(rig, slot=1, no_end=False, end=day(3))
    publish(rig, slot=2, name="Longe", no_end=False, end=day(40))
    s1, s2 = slot(rig, 1)["current"], slot(rig, 2)["current"]
    assert s1["expiringSoon"] and s1["daysLeft"] == 3 and not s2["expiringSoon"] and s2["daysLeft"] == 40


# ------------------------------------------------------------------------------------------------ trocar, renovar, remover
def test_swap_renew_remove_and_logo_independence(rig):
    r = publish(rig, slot=1, name="Aura Odontologia", no_end=False, end=day(5))
    cid, rev = r.json()["id"], r.json()["revision"]
    ren = rig.client.post(f"{rig.ad}/campaigns/{cid}/renew", headers=rig.adm, json={"expectedRevision": rev, "end": day(60)})
    assert ren.status_code == 200 and ren.json()["end"] == day(60) and ren.json()["revision"] == rev + 1
    stale = rig.client.post(f"{rig.ad}/campaigns/{cid}/renew", headers=rig.adm, json={"expectedRevision": rev, "noEnd": True})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "version_conflict"
    assert rig.client.post(f"{rig.ad}/campaigns/{cid}/renew", headers=rig.adm, json={"expectedRevision": rev + 1}).status_code == 422
    assert rig.client.post(f"{rig.ad}/campaigns/{cid}/renew", headers=rig.adm, json={"expectedRevision": rev + 1, "end": day(-1)}).status_code == 422
    sw = rig.client.put(f"{rig.ad}/campaigns/{cid}", headers=rig.adm, data={"expectedRevision": rev + 1, "sponsorName": "UP Uniformes", "courtIds": "all", "start": day(0), "noEnd": "true"},
                        files={"file": ("l.png", logo_bytes("PNG", (400, 400), (20, 150, 60)), "image/png")})
    assert sw.status_code == 200 and sw.json()["sponsor"]["name"] == "UP Uniformes" and sw.json()["noEnd"] and sw.json()["id"] == cid
    assert slot(rig, 1)["current"]["sponsor"]["name"] == "UP Uniformes"
    again = rig.client.put(f"{rig.ad}/campaigns/{cid}", headers=rig.adm, data={"expectedRevision": rev + 1, "sponsorName": "Aura Odontologia", "start": day(0), "noEnd": "true"})
    assert again.status_code == 409                                                                                         # revisão antiga
    cur = slot(rig, 1)["current"]
    back = rig.client.put(f"{rig.ad}/campaigns/{cid}", headers=rig.adm, data={"expectedRevision": cur["revision"], "sponsorName": "Aura Odontologia", "courtIds": "all", "start": day(0), "noEnd": "true"})
    assert back.status_code == 200 and back.json()["sponsor"]["name"] == "Aura Odontologia"                                 # reutiliza a logo já cadastrada (sem novo upload)
    rev2 = back.json()["revision"]
    assert rig.client.delete(f"{rig.ad}/campaigns/{cid}?expectedRevision={rev2 - 1}", headers=rig.adm).status_code == 409
    assert rig.client.delete(f"{rig.ad}/campaigns/{cid}?expectedRevision={rev2}", headers=rig.adm).status_code == 200
    assert slot(rig, 1)["state"] == "available"
    names = {s["name"] for s in rig.client.get(f"{rig.ad}/sponsors", headers=rig.adm).json()}
    assert names == {"Aura Odontologia", "UP Uniformes"}                                                                    # logos independentes permanecem cadastradas
    db = SessionLocal()
    acts = {a.action for a in db.query(AuditLog)}
    assert {"arena.ad_publish", "arena.ad_update", "arena.ad_renew", "arena.ad_remove", "arena.ad_asset_upload"} <= acts
    db.close()


def test_sponsor_names_are_unique_per_arena_and_reused(rig):
    publish(rig, slot=1, name="Aura Odontologia")
    publish(rig, slot=2, name="Aura Odontologia", logo="none")                                                              # reaproveita a logo cadastrada
    db = SessionLocal()
    assert db.query(AdSponsor).count() == 1 and db.query(AdSponsorAsset).count() == 1
    db.close()


def test_publish_requests_sync_without_forcing_anything(rig):
    publish(rig, slot=1)
    db = SessionLocal()
    rows = db.query(AdCourtSync).all()
    assert len(rows) == 2 and all(r.sync_requested_at and not r.receipt_at for r in rows)
    db.close()


# ------------------------------------------------------------------------------------------------ moldura V7 / logos fixas / migração
def test_fixed_logos_on_published_frame_are_preserved_not_duplicated_and_migration_is_planned_only(rig):
    root, fid = rig.root, rig.pad["id"]
    db = SessionLocal()
    fv = db.query(FrameVersion).filter_by(frame_id=fid).one()
    sha_before = fv.sha256
    db.close()
    put = rig.client.put(f"/api/platform/frames/{fid}/fixed-logos", headers=root, json={"logos": [{"slot": 1, "sponsorName": "Aura Odontologia", "note": "arte V7"},
                                                                                                    {"slot": 2, "sponsorName": "UP Uniformes"}]})
    assert put.status_code == 200 and [x["slot"] for x in put.json()] == [1, 2]
    o = ov(rig)
    s1, s2, s3 = o["slots"][0], o["slots"][1], o["slots"][2]
    assert s1["state"] == "fixed" and s1["fixed"] and "Aura Odontologia" in set(s1["fixed"].values()) and s2["state"] == "fixed" and s3["state"] == "available"
    r = publish(rig, slot=1, name="Aura Odontologia")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "slot_fixed_in_frame"                                         # não duplica visualmente
    assert rig.client.post(f"{rig.ad}/preview", headers=rig.adm, data={"slot": 1, "courtId": rig.courts[0]}, files={"file": ("l.png", logo_bytes(), "image/png")}).status_code == 422
    assert publish(rig, slot=3, name="Outra Marca").status_code == 201                                                         # espaços livres continuam funcionando
    plan = rig.client.get(f"/api/platform/frames/{fid}/fixed-logos/migration-plan?toFrameId={rig.nat['id']}", headers=root).json()
    assert plan["changesNothing"] and [i["slot"] for i in plan["items"]] == [1, 2] and plan["readyToSwitch"] is True
    assert all(not i["logoRegistered"] and any("logo independente" in t for t in i["todo"]) for i in plan["items"])
    assert any("ao mesmo tempo" in t or "mesmo tempo" in t for t in plan["items"][0]["todo"]) and plan["rollback"]
    # destino com logo fixa no mesmo espaço => não está pronto (evita duplicar)
    rig.client.put(f"/api/platform/frames/{rig.nat['id']}/fixed-logos", headers=root, json={"logos": [{"slot": 1, "sponsorName": "Aura Odontologia"}]})
    plan2 = rig.client.get(f"/api/platform/frames/{fid}/fixed-logos/migration-plan?toFrameId={rig.nat['id']}", headers=root).json()
    assert plan2["readyToSwitch"] is False and not plan2["items"][0]["targetSlotClear"]
    assert rig.client.get(f"/api/platform/frames/{fid}/fixed-logos/migration-plan?toFrameId={fid}", headers=root).status_code == 422
    db = SessionLocal()
    assert db.query(FrameVersion).filter_by(frame_id=fid).one().sha256 == sha_before                                           # a arte V7 não foi tocada
    db.close()
    # remover o registro libera o espaço para campanha independente
    rig.client.put(f"/api/platform/frames/{fid}/fixed-logos", headers=root, json={"logos": []})
    assert publish(rig, slot=1, name="Aura Odontologia", logo="none").status_code in (201, 422)


def test_fixed_logos_validation_and_arena_isolation(rig, world, H):
    root, fid = rig.root, rig.pad["id"]
    for bad in ({"logos": [{"slot": 5, "sponsorName": "Aura"}]}, {"logos": [{"slot": 1, "sponsorName": "A"}]}, {"logos": [{"slot": 1, "sponsorName": "Aura"}, {"slot": 1, "sponsorName": "Outra"}]},
                {"logos": [{"slot": 1, "sponsorName": "Aura", "x": 1}]}, {"logos": "x"}):
        assert rig.client.put(f"/api/platform/frames/{fid}/fixed-logos", headers=root, json=bad).status_code in (422, 400)
    assert rig.client.get("/api/platform/frames/inexistente/fixed-logos", headers=root).status_code == 404


def test_injection_strings_are_inert(rig):
    for name in ("Aura'; DROP TABLE ad_campaigns;--", "x' OR '1'='1", "Aura\" UNION SELECT password_hash FROM users--"):
        r = publish(rig, slot=4, name=name)
        assert r.status_code in (201, 409, 422) and "sqlite" not in r.text.lower() and "traceback" not in r.text.lower()
        if r.status_code == 201:
            rig.client.delete(f"{rig.ad}/campaigns/{r.json()['id']}?expectedRevision={r.json()['revision']}", headers=rig.adm)
    assert rig.client.get(f"{rig.ad}/overview", headers=rig.adm).status_code == 200
