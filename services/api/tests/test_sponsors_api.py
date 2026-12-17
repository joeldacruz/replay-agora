"""Patrocinadores/publicidade por camada — API do Portal: autenticação, isolamento por arena, uploads, vigência, conflitos, concorrência,
mapa de espaços, composição determinística e prévia. Banco/armazenamento temporários (conftest)."""
import hashlib
import io
import json
import struct
import zlib

import pytest
from PIL import Image

from ad_helpers import (H as FH, P, SLOT_GEOM, W, WINDOW, day, frame_png, logo_bytes, mk_campaign, mk_frame, mk_sponsor, put_slots,
                        setup_ready, upload)
from app import ad_compose, ad_service as svc
from app.db import SessionLocal
from app.models import AdCampaign, AdDerivedFrame, AuditLog, FrameVersion


# ------------------------------------------------------------------------------------------------ autenticação e isolamento
ROUTES = [("get", "/arenas/{A}/sponsors"), ("post", "/arenas/{A}/sponsors"), ("get", "/sponsors/x"), ("patch", "/sponsors/x"),
          ("post", "/sponsors/x/assets"), ("get", "/sponsor-assets/x/image"), ("get", "/arenas/{A}/sponsor-campaigns"),
          ("post", "/arenas/{A}/sponsor-campaigns"), ("get", "/sponsor-campaigns/x"), ("patch", "/sponsor-campaigns/x"),
          ("post", "/sponsor-campaigns/x/suspend"), ("post", "/sponsor-campaigns/x/resume"), ("post", "/sponsor-campaigns/x/renew"),
          ("post", "/sponsor-campaigns/x/preview"), ("post", "/arenas/{A}/sponsor-campaigns/preview"), ("get", "/frames/x/ad-slots"),
          ("put", "/frames/x/ad-slots"), ("get", "/arenas/{A}/ad-slot-templates")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_all_routes_require_global_admin_with_mfa(client, world, H, method, path):
    p = P + path.replace("{A}", world.A.id)
    assert getattr(client, method)(p).status_code == 401
    for who in ("a_admin_arena", "a_op_arena", "a_user"):
        r = getattr(client, method)(p, headers=H(who))
        assert r.status_code in (401, 403), (who, r.status_code)


def test_cross_arena_references_are_refused(client, world, H):
    root = H("root")
    sa, aa, fa = setup_ready(client, root, world.A.id)
    sb, ab, fb = setup_ready(client, root, world.B.id, "Outro")
    court_b = client.get(f"/api/arena/{world.B.id}/courts", headers=H("b_admin_arena")).json()[0]["id"]
    court_a = client.get(f"/api/arena/{world.A.id}/courts", headers=H("a_admin_arena")).json()[0]["id"]
    # patrocinador/logo/quadra/moldura de OUTRA arena => 404, nunca criação
    assert mk_campaign(client, root, world.B.id, sa["id"]).status_code == 404
    assert mk_campaign(client, root, world.A.id, sa["id"], assetId=ab["id"]).status_code == 404
    assert mk_campaign(client, root, world.A.id, sa["id"], courtIds=[court_b]).status_code == 404
    assert client.post(f"{P}/arenas/{world.A.id}/sponsor-campaigns/preview", headers=root,
                       json={"frameId": fb["id"], "courtId": court_a}).status_code == 404
    c = mk_campaign(client, root, world.A.id, sa["id"], courtIds=[court_a])
    assert c.status_code == 201
    cid = c.json()["id"]
    # trocar para logo ou quadra de outra arena
    rev = c.json()["revision"]
    assert client.patch(f"{P}/sponsor-campaigns/{cid}", headers=root, json={"expectedRevision": rev, "assetId": ab["id"]}).status_code == 404
    assert client.patch(f"{P}/sponsor-campaigns/{cid}", headers=root, json={"expectedRevision": rev, "courtIds": [court_b]}).status_code == 404
    # listagens são escopadas
    assert {x["id"] for x in client.get(f"{P}/arenas/{world.B.id}/sponsor-campaigns", headers=root).json()} == set()
    assert [x["id"] for x in client.get(f"{P}/arenas/{world.A.id}/sponsors", headers=root).json()] == [sa["id"]]


# ------------------------------------------------------------------------------------------------ patrocinadores e uploads
def test_sponsor_crud_duplicates_and_audit(client, world, H):
    root = H("root")
    s = mk_sponsor(client, root, world.A.id)
    assert client.post(f"{P}/arenas/{world.A.id}/sponsors", headers=root, json={"name": "Aura Odontologia"}).status_code == 409
    assert mk_sponsor(client, root, world.B.id)["arenaId"] == world.B.id                     # mesmo nome em outra arena é permitido
    for bad in ({"name": "x"}, {"name": "a<b>c"}, {"name": "Ok Nome", "extra": 1}, {"name": "Nome\nquebra"}):
        assert client.post(f"{P}/arenas/{world.A.id}/sponsors", headers=root, json=bad).status_code == 422, bad
    r = client.patch(f"{P}/sponsors/{s['id']}", headers=root, json={"name": "Aura Especializada", "notes": "ok"})
    assert r.status_code == 200 and r.json()["name"] == "Aura Especializada"
    db = SessionLocal()
    acts = [a.action for a in db.query(AuditLog).filter(AuditLog.arena_id == world.A.id)]
    assert "platform.ad_sponsor_create" in acts and "platform.ad_sponsor_update" in acts
    db.close()


@pytest.mark.parametrize("fmt,mime", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")])
def test_valid_logo_formats_preserve_original_and_normalize(client, world, H, fmt, mime):
    root = H("root")
    s = mk_sponsor(client, root, world.A.id)
    raw = logo_bytes(fmt)
    r = upload(client, root, s["id"], raw, name="qualquer.bin", mime="application/octet-stream")      # nome/Content-Type não importam
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["mime"] == mime and a["sha256"] == hashlib.sha256(raw).hexdigest() and (a["width"], a["height"]) == (400, 200)
    orig = client.get(f"{P}/sponsor-assets/{a['id']}/image", headers=root, params={"kind": "original"})
    assert orig.content == raw and orig.headers["content-type"] == mime                        # ORIGINAL preservado byte a byte
    norm = client.get(f"{P}/sponsor-assets/{a['id']}/image", headers=root)
    im = Image.open(io.BytesIO(norm.content))
    assert im.format == "PNG" and im.mode == "RGBA" and not im.info.get("exif") and not im.info.get("icc_profile")
    assert norm.headers["cache-control"] == "private, no-store" and norm.headers["x-content-type-options"] == "nosniff"


def _png_with_dims(w, h):
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\x00" * 10)) + chunk(b"IEND", b"")


def _animated_webp():
    b = io.BytesIO()
    frames = [Image.new("RGB", (64, 64), c) for c in ((255, 0, 0), (0, 255, 0))]
    frames[0].save(b, "WEBP", save_all=True, append_images=frames[1:], duration=100)
    return b.getvalue()


def _gif():
    b = io.BytesIO()
    Image.new("P", (64, 64)).save(b, "GIF")
    return b.getvalue()


BAD_UPLOADS = {
    "vazio": b"", "texto renomeado .png": b"isto nao e imagem" * 50, "SVG": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    "HTML/script": b"<html><script>alert(1)</script></html>", "GIF": _gif(), "WEBP animado": _animated_webp(),
    "PNG truncado": logo_bytes("PNG")[:60], "JPEG truncado": logo_bytes("JPEG")[:200], "PNG enorme (decompression bomb)": _png_with_dims(60000, 60000),
    "PNG minúsculo": logo_bytes("PNG", (8, 8)), "executável": b"MZ" + b"\x00" * 500, "PDF": b"%PDF-1.4\n" + b"x" * 300,
    "acima de 5 MB": b"\x89PNG\r\n\x1a\n" + b"\x00" * (5 * 1024 * 1024 + 10),
    "PNG com cabeçalho de JPEG": b"\xff\xd8\xff" + logo_bytes("PNG")[3:],
}


@pytest.mark.parametrize("name", list(BAD_UPLOADS))
def test_malicious_or_invalid_uploads_are_rejected_without_side_effects(client, world, H, name):
    root = H("root")
    s = mk_sponsor(client, root, world.A.id)
    r = upload(client, root, s["id"], BAD_UPLOADS[name], name="logo.png", mime="image/png")
    assert r.status_code in (413, 422), (name, r.status_code)
    assert client.get(f"{P}/sponsors/{s['id']}", headers=root).json()["assets"] == []


def test_upload_filename_is_never_used_for_storage(client, world, H):
    root = H("root")
    s = mk_sponsor(client, root, world.A.id)
    r = upload(client, root, s["id"], name="../../../etc/passwd.png")
    assert r.status_code == 201
    db = SessionLocal()
    from app.models import AdSponsorAsset
    x = db.query(AdSponsorAsset).one()
    assert x.storage_key.startswith(f"arenas/{world.A.id}/adlogos/") and ".." not in x.storage_key and "passwd" not in x.storage_key
    db.close()


# ------------------------------------------------------------------------------------------------ mapa de espaços
def test_slot_map_validation_templates_previous_and_concurrency(client, world, H):
    root = H("root")
    f = mk_frame(client, root, world.A.id)
    fid = f["id"]
    cur = client.get(f"{P}/frames/{fid}/ad-slots", headers=root).json()
    assert cur["mapped"] == 0 and cur["refWidth"] == W and cur["window"] == WINDOW
    def put(slots, **kw):
        c = client.get(f"{P}/frames/{fid}/ad-slots", headers=root).json()
        return client.put(f"{P}/frames/{fid}/ad-slots", headers=root, json={"expectedRevision": c["revision"], "slots": slots, **kw})
    g = lambda **k: {**SLOT_GEOM[1], **k}
    bad = [
        [{"slot": 1, "geometry": g(y=400)}],                                  # invade a janela do vídeo
        [{"slot": 1, "geometry": g(x=900, w=300)}],                           # fora da imagem
        [{"slot": 1, "geometry": g(w=10)}],                                   # pequeno demais
        [{"slot": 1, "geometry": g(padding=200)}],                            # margem interna excessiva
        [{"slot": 1, "geometry": g(radius=500)}],
        [{"slot": 1, "geometry": g(extra=1)}],
        [{"slot": 1, "geometry": SLOT_GEOM[1]}, {"slot": 2, "geometry": g(x=100)}],     # sobreposição
        [{"slot": 1, "geometry": SLOT_GEOM[1]}, {"slot": 1, "geometry": SLOT_GEOM[2]}],  # espaço repetido
        [{"slot": 5, "geometry": SLOT_GEOM[1]}],
        [{"slot": 1, "geometry": SLOT_GEOM[1], "appearance": {"fill": "red"}}],
        [{"slot": 1, "geometry": SLOT_GEOM[1], "appearance": {"fill": "#FFFFFF", "x": 1}}],
    ]
    for slots in bad:
        assert put(slots).status_code == 422, slots
    assert client.get(f"{P}/frames/{fid}/ad-slots", headers=root).json()["mapped"] == 0
    stale = client.get(f"{P}/frames/{fid}/ad-slots", headers=root).json()["revision"]
    r = put([{"slot": n, "geometry": SLOT_GEOM[n]} for n in (1, 2, 3, 4)], saveTemplateAs="Layout vertical padrão")
    assert r.status_code == 200 and r.json()["mapped"] == 4
    # concorrência: revisão antiga => 409 com a revisão atual
    old = client.put(f"{P}/frames/{fid}/ad-slots", headers=root, json={"expectedRevision": stale, "slots": []})
    assert old.status_code == 409 and old.json()["detail"]["code"] == "version_conflict" and old.json()["detail"]["currentRevision"]
    # modelo reutilizável em outra moldura do mesmo layout
    f2 = mk_frame(client, root, world.A.id, "Ano Novo", seed=3)
    tid = r.json()["templates"][0]["id"]
    r2 = client.put(f"{P}/frames/{f2['id']}/ad-slots", headers=root, json={"expectedRevision": client.get(f"{P}/frames/{f2['id']}/ad-slots", headers=root).json()["revision"],
                                                                         "source": "template", "templateId": tid})
    assert r2.status_code == 200 and r2.json()["mapped"] == 4
    # moldura anterior de OUTRA moldura (mesma arena) e proporção incompatível
    f3 = mk_frame(client, root, world.A.id, "Padrão", seed=5)
    r3 = client.put(f"{P}/frames/{f3['id']}/ad-slots", headers=root, json={"expectedRevision": "x" * 3, "source": "previous", "fromFrameId": fid})
    assert r3.status_code == 409                                            # expectedRevision errada
    c3 = client.get(f"{P}/frames/{f3['id']}/ad-slots", headers=root).json()["revision"]
    assert client.put(f"{P}/frames/{f3['id']}/ad-slots", headers=root, json={"expectedRevision": c3, "source": "previous", "fromFrameId": fid}).json()["mapped"] == 4
    # modelo/moldura de outra arena são invisíveis
    fb = mk_frame(client, root, world.B.id, "Moldura B")
    cb = client.get(f"{P}/frames/{fb['id']}/ad-slots", headers=root).json()["revision"]
    assert client.put(f"{P}/frames/{fb['id']}/ad-slots", headers=root, json={"expectedRevision": cb, "source": "template", "templateId": tid}).status_code == 404
    assert client.put(f"{P}/frames/{fb['id']}/ad-slots", headers=root, json={"expectedRevision": cb, "source": "previous", "fromFrameId": fid}).status_code == 404


def test_slot_map_scales_between_compatible_resolutions_and_refuses_incompatible(client, world, H):
    root = H("root")
    big = mk_frame(client, root, world.A.id, "Grande")
    assert put_slots(client, root, big["id"]).status_code == 200
    half = mk_frame(client, root, world.A.id, "Metade", size=(540, 960))
    cur = client.get(f"{P}/frames/{half['id']}/ad-slots", headers=root).json()
    r = client.put(f"{P}/frames/{half['id']}/ad-slots", headers=root, json={"expectedRevision": cur["revision"], "source": "previous", "fromFrameId": big["id"]})
    assert r.status_code == 200 and r.json()["refWidth"] == 540
    assert r.json()["slots"][0]["geometry"]["w"] == 120 and r.json()["slots"][0]["geometry"]["x"] == 20       # proporcional
    wide = mk_frame(client, root, world.A.id, "Larga", size=(960, 540), seed=7)
    cw = client.get(f"{P}/frames/{wide['id']}/ad-slots", headers=root).json()["revision"]
    r = client.put(f"{P}/frames/{wide['id']}/ad-slots", headers=root, json={"expectedRevision": cw, "source": "previous", "fromFrameId": big["id"]})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "incompatible_dimensions"


# ------------------------------------------------------------------------------------------------ campanhas: vigência, conflitos, concorrência
def test_campaign_create_validation(client, world, H):
    root = H("root")
    s, a, f = setup_ready(client, root, world.A.id)
    A = world.A.id
    bad = [dict(slot=0), dict(slot=5), dict(slot="1"), dict(slot=True), dict(start="2026-02-30"), dict(start="26-1-1"), dict(start="2026/01/01"),
           dict(start=day(5), end=day(1)), dict(end=None), dict(courtIds=[]), dict(courtIds="todas"), dict(courtIds=["x" * 100]), dict(courtIds=[1]),
           dict(placement={"scale": 5}), dict(placement={"scale": 0.01}), dict(placement={"dx": 9}), dict(placement={"hack": 1}), dict(placement={"trim": "sim"}),
           dict(placement={"background": "red"}), dict(extra="x"), dict(enabled="sim"), dict(start="1999-01-01"), dict(notes="n" * 600)]
    for kw in bad:
        r = mk_campaign(client, root, A, s["id"], **kw)
        assert r.status_code == 422, (kw, r.status_code, r.text)
    assert client.get(f"{P}/arenas/{A}/sponsor-campaigns", headers=root).json() == []
    ok = mk_campaign(client, root, A, s["id"], end=None, noEnd=True)
    assert ok.status_code == 201 and ok.json()["end"] is None and ok.json()["phase"] == "active"


def test_overlap_rules_inclusive_dates_slots_courts_and_drafts(client, world, H):
    root = H("root")
    A = world.A.id
    s1, _, _ = setup_ready(client, root, A)
    s2 = mk_sponsor(client, root, A, "Segunda Marca")
    upload(client, root, s2["id"])
    courts = [c["id"] for c in client.get(f"/api/arena/{A}/courts", headers=H("a_admin_arena")).json()]
    c1 = mk_campaign(client, root, A, s1["id"], slot=1, courtIds=[courts[0]], start=day(0), end=day(10))
    assert c1.status_code == 201
    r = mk_campaign(client, root, A, s2["id"], slot=1, courtIds="all", start=day(10), end=day(20))             # término inclusivo => colide em day(10)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "slot_conflict" and r.json()["detail"]["conflicts"][0]["campaignId"] == c1.json()["id"]
    assert mk_campaign(client, root, A, s2["id"], slot=1, courtIds="all", start=day(11), end=day(20)).status_code == 201     # dia seguinte: livre
    assert mk_campaign(client, root, A, s2["id"], slot=2, courtIds="all", start=day(0), end=day(10)).status_code == 201      # outro espaço: livre
    assert mk_campaign(client, root, A, s2["id"], slot=1, courtIds=[courts[1]], start=day(0), end=day(10)).status_code == 201  # outra quadra: livre
    assert mk_campaign(client, root, A, s2["id"], slot=1, courtIds=[courts[0]], start=day(-40), end=day(-1)).status_code == 201  # passado: livre
    d = mk_campaign(client, root, A, s2["id"], slot=1, courtIds=[courts[0]], start=day(0), end=day(10), draft=True)
    assert d.status_code == 201 and d.json()["phase"] == "draft"                                                # rascunho não bloqueia
    sp = mk_campaign(client, root, A, s2["id"], slot=3, courtIds="all", start=day(0), end=day(10), enabled=False)
    assert sp.status_code == 201 and sp.json()["phase"] == "suspended"
    assert mk_campaign(client, root, A, s1["id"], slot=3, courtIds="all", start=day(0), end=day(10)).status_code == 201       # suspensa não bloqueia
    r = client.post(f"{P}/sponsor-campaigns/{sp.json()['id']}/resume", headers=root, json={"expectedRevision": sp.json()["revision"]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "slot_conflict"                              # retomar reconfere o espaço
    assert mk_campaign(client, root, A, s1["id"], slot=4, courtIds="all", start=day(5), end=None, noEnd=True).status_code == 201
    assert mk_campaign(client, root, A, s2["id"], slot=4, courtIds="all", start=day(500), end=None, noEnd=True).status_code == 409   # sem prazo ocupa para sempre


def test_revision_control_suspend_renew_and_phases(client, world, H):
    root = H("root")
    A = world.A.id
    s, a, f = setup_ready(client, root, A)
    c = mk_campaign(client, root, A, s["id"], start=day(3), end=day(6)).json()
    assert c["phase"] == "scheduled"
    cid, rev = c["id"], c["revision"]
    r = client.patch(f"{P}/sponsor-campaigns/{cid}", headers=root, json={"expectedRevision": rev, "notes": "primeira"})
    assert r.status_code == 200 and r.json()["revision"] == rev + 1
    stale = client.patch(f"{P}/sponsor-campaigns/{cid}", headers=root, json={"expectedRevision": rev, "notes": "defasada"})
    assert stale.status_code == 409 and stale.json()["detail"]["currentRevision"] == rev + 1 and stale.json()["detail"]["code"] == "version_conflict"
    assert client.patch(f"{P}/sponsor-campaigns/{cid}", headers=root, json={"notes": "sem revisão"}).status_code == 422
    rev += 1
    r = client.post(f"{P}/sponsor-campaigns/{cid}/suspend", headers=root, json={"expectedRevision": rev})
    assert r.status_code == 200 and r.json()["phase"] == "suspended"
    assert client.post(f"{P}/sponsor-campaigns/{cid}/suspend", headers=root, json={"expectedRevision": rev}).status_code == 409
    r = client.post(f"{P}/sponsor-campaigns/{cid}/renew", headers=root, json={"expectedRevision": r.json()["revision"], "end": day(40)})
    assert r.status_code == 200 and r.json()["end"] == day(40) and r.json()["phase"] == "scheduled"
    r2 = client.post(f"{P}/sponsor-campaigns/{cid}/renew", headers=root, json={"expectedRevision": r.json()["revision"], "end": day(1)})
    assert r2.status_code == 422                                                   # término anterior ao início
    r3 = client.post(f"{P}/sponsor-campaigns/{cid}/renew", headers=root, json={"expectedRevision": r.json()["revision"], "noEnd": True})
    assert r3.status_code == 200 and r3.json()["end"] is None
    db = SessionLocal()
    acts = [x.action for x in db.query(AuditLog).filter(AuditLog.arena_id == A, AuditLog.resource_id == cid)]
    assert {"platform.ad_campaign_create", "platform.ad_campaign_update", "platform.ad_campaign_suspend", "platform.ad_campaign_renew"} <= set(acts)
    db.close()


def test_threads_cannot_create_two_overlapping_campaigns(client, world, H):
    import threading
    root = H("root")
    A = world.A.id
    s, _, _ = setup_ready(client, root, A)
    codes = []

    def go():
        codes.append(mk_campaign(client, root, A, s["id"], slot=2, start=day(0), end=day(9)).status_code)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert codes.count(201) == 1 and set(codes) <= {201, 409}
    assert len(client.get(f"{P}/arenas/{A}/sponsor-campaigns", headers=root).json()) == 1


# ------------------------------------------------------------------------------------------------ composição, cache e prévia
def _png(r):
    return Image.open(io.BytesIO(r.content)).convert("RGBA")


def test_preview_changes_only_the_slot_and_keeps_window_transparent(client, world, H):
    root = H("root")
    A = world.A.id
    s, a, f = setup_ready(client, root, A)
    court = client.get(f"/api/arena/{A}/courts", headers=H("a_admin_arena")).json()[0]["id"]
    base = Image.open(io.BytesIO(frame_png())).convert("RGBA")
    body = {"frameId": f["id"], "courtId": court, "draft": {"slot": 2, "assetId": a["id"], "placement": {"scale": 0.8}}}
    r = client.post(f"{P}/arenas/{A}/sponsor-campaigns/preview", headers=root, json=body)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    out = _png(r)
    assert out.size == base.size
    from PIL import ImageChops
    diff = ImageChops.difference(base, out)
    g = SLOT_GEOM[2]
    box = diff.getbbox(alpha_only=False)                          # RGBA: sem alpha_only o bbox ignora diferenças de cor
    assert box is not None and box[0] >= g["x"] and box[2] <= g["x"] + g["w"] and box[1] >= g["y"] and box[3] <= g["y"] + g["h"]
    assert out.crop((WINDOW["x"], WINDOW["y"], WINDOW["x"] + WINDOW["w"], WINDOW["y"] + WINDOW["h"])).getchannel("A").getextrema() == (0, 0)   # janela do vídeo transparente
    meta = json.loads(r.headers["x-preview-meta"])
    assert meta["slots"] == [2] and meta["baseSha256"]
    # deterministas
    assert client.post(f"{P}/arenas/{A}/sponsor-campaigns/preview", headers=root, json=body).content == r.content
    # espaço sem mapa, logo de outro patrocinador/arena, rascunho malformado
    assert client.post(f"{P}/arenas/{A}/sponsor-campaigns/preview", headers=root, json={**body, "draft": {"slot": 9, "assetId": a["id"]}}).status_code == 422
    assert client.post(f"{P}/arenas/{A}/sponsor-campaigns/preview", headers=root, json={**body, "draft": {"slot": 2, "assetId": a["id"], "x": 1}}).status_code == 422
    # modo completo usa o FFmpeg com a geometria real
    full = client.post(f"{P}/arenas/{A}/sponsor-campaigns/preview", headers=root, json={**body, "mode": "full"})
    assert full.status_code == 200 and _png(full).size == (1080, 1920)


def test_logo_adjustments_are_proportional_and_reversible_trim(client, world, H):
    # ajuste proporcional: nunca deforma
    g = SLOT_GEOM[1]
    x, y, w, h = ad_compose.logo_rect(g, 400, 200, ad_compose.validate_placement({}))
    assert abs(w / h - 2.0) < 0.02 and w <= g["w"] - 2 * g["padding"] and h <= g["h"] - 2 * g["padding"]
    assert (w, h) == (224, 112)                                                       # aproveita praticamente toda a largura útil
    small = ad_compose.logo_rect(g, 400, 200, ad_compose.validate_placement({"scale": 0.5}))
    assert small[2] == 112 and small[3] == 56
    # deslocamento nunca empurra a logo para fora do espaço
    far = ad_compose.logo_rect(g, 400, 200, ad_compose.validate_placement({"dx": 0.5, "dy": -0.5}))
    assert far[0] + far[2] <= g["w"] - g["padding"] and far[1] >= g["padding"]
    # recorte de margens: só calcula a caixa (reversível) e ignora recortes exagerados
    img = Image.new("RGBA", (200, 100), (255, 255, 255, 255))
    img.paste((200, 0, 0, 255), (50, 20, 150, 80))
    assert ad_compose.trim_box(img, 8) == (50, 20, 150, 80)
    tiny = Image.new("RGBA", (200, 100), (255, 255, 255, 255))
    tiny.paste((0, 0, 0, 255), (100, 50, 105, 55))
    assert ad_compose.trim_box(tiny, 8) is None
    transp = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    transp.paste((0, 200, 0, 255), (10, 10, 110, 90))
    assert ad_compose.trim_box(transp, 8) == (10, 10, 110, 90)
    # cores originais preservadas (sem recolorir): pixel central do logo vermelho continua vermelho
    s, a, f = setup_ready(client, H("root"), world.A.id)
    png = svc._read_png(__import__("app.models", fromlist=["x"]).AdSponsorAsset.__mro__[0].__name__ and SessionLocal().query(__import__("app.models", fromlist=["x"]).AdSponsorAsset).one().norm_storage_key)
    out = Image.open(io.BytesIO(ad_compose.compose_frame(frame_png(), [{"slot": 1, "geometry": SLOT_GEOM[1], "appearance": {"fill": "#FFFFFF"},
                                                                         "logo_png": png, "placement": {}}], WINDOW))).convert("RGBA")
    cx, cy = SLOT_GEOM[1]["x"] + SLOT_GEOM[1]["w"] // 2, SLOT_GEOM[1]["y"] + SLOT_GEOM[1]["h"] // 2
    assert out.getpixel((cx, cy)) == (220, 30, 30, 255)


def test_derived_frames_use_content_cache_selfheal_and_integrity(client, world, H):
    root = H("root")
    A = world.A.id
    s, a, f = setup_ready(client, root, A)
    court_id = client.get(f"/api/arena/{A}/courts", headers=H("a_admin_arena")).json()[0]["id"]
    c = mk_campaign(client, root, A, s["id"], courtIds=[court_id]).json()
    db = SessionLocal()
    from app.models import Court, Frame
    court, frame = db.get(Court, court_id), db.get(Frame, f["id"])
    ver = svc.current_version(db, frame)
    from app import ad_rules
    d1 = svc.derived_for(db, court, ver, ad_rules.today_sp())
    d2 = svc.derived_for(db, court, ver, ad_rules.today_sp())
    assert d1 == d2 and db.query(AdDerivedFrame).count() == 1                          # mesma entrada => mesma moldura derivada (cache)
    assert d1["id"] != ver.id and d1["sha256"] != ver.sha256                          # id próprio: não reutiliza id/versão da base
    assert db.query(FrameVersion).filter_by(frame_id=frame.id).count() == 1            # nenhuma versão manual de moldura criada
    base_sha = hashlib.sha256(svc._read_png(ver.storage_key)).hexdigest()
    # alteração de campanha => nova chave (nova imagem), a antiga fica
    camp = db.get(AdCampaign, c["id"])
    camp.placement_json = json.dumps(ad_compose.validate_placement({"scale": 0.6}), sort_keys=True)
    svc.touch(db, camp)
    db.flush()
    d3 = svc.derived_for(db, court, ver, ad_rules.today_sp())
    assert d3["id"] != d1["id"] and d3["sha256"] != d1["sha256"] and db.query(AdDerivedFrame).count() == 2
    # arquivo derivado removido => recompõe sozinho com o mesmo conteúdo
    from app import storage
    row = db.get(AdDerivedFrame, d3["id"])
    storage.delete(row.storage_key)
    d4 = svc.derived_for(db, court, ver, ad_rules.today_sp())
    assert d4["sha256"] == d3["sha256"] and storage.path_for(db.query(AdDerivedFrame).filter_by(cache_key=d4["cacheKey"]).one().storage_key).exists()
    # moldura-base adulterada => recusa (nunca compõe sobre arquivo divergente)
    storage.path_for(ver.storage_key).write_bytes(b"adulterado")
    camp.placement_json = json.dumps(ad_compose.validate_placement({"scale": 0.7}), sort_keys=True)
    svc.touch(db, camp)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        svc.derived_for(db, court, ver, ad_rules.today_sp())
    assert e.value.status_code == 409 and e.value.detail["code"] == "integrity" and base_sha == ver.sha256
    db.rollback()
    db.close()


def test_incompatible_frames_are_flagged_not_drawn_in_arbitrary_coordinates(client, world, H):
    root = H("root")
    A = world.A.id
    s = mk_sponsor(client, root, A)
    assert upload(client, root, s["id"]).status_code == 201
    f = mk_frame(client, root, A)                                                     # sem mapa de espaços
    court_id = client.get(f"/api/arena/{A}/courts", headers=H("a_admin_arena")).json()[0]["id"]
    mk_campaign(client, root, A, s["id"], courtIds=[court_id])
    db = SessionLocal()
    from app import ad_rules
    from app.models import Court, Frame
    court = db.get(Court, court_id)
    ver = svc.current_version(db, db.get(Frame, f["id"]))
    occupied, incompatible = svc.occupied_slots(db, court, ver, ad_rules.today_sp())
    assert occupied == [] and incompatible[0]["slot"] == 1
    assert svc.derived_for(db, court, ver, ad_rules.today_sp()) is None               # usa a moldura-base, sem desenhar nada
    v = svc.variants_for(db, court, ver, ad_rules.today_sp())
    assert v["state"] == "incompatible" and v["variants"] == []
    db.close()


def test_variants_follow_campaign_dates_and_expire_without_central(client, world, H):
    root = H("root")
    A = world.A.id
    s, a, f = setup_ready(client, root, A)
    court_id = client.get(f"/api/arena/{A}/courts", headers=H("a_admin_arena")).json()[0]["id"]
    mk_campaign(client, root, A, s["id"], slot=1, courtIds=[court_id], start=day(2), end=day(4))
    mk_campaign(client, root, A, s["id"], slot=2, courtIds=[court_id], start=day(4), end=None, noEnd=True)
    db = SessionLocal()
    from app import ad_rules
    from app.models import Court, Frame
    court = db.get(Court, court_id)
    ver = svc.current_version(db, db.get(Frame, f["id"]))
    v = svc.variants_for(db, court, ver, ad_rules.today_sp(), horizon=10)
    assert v["validUntil"] == day(9) and v["state"] == "ok"
    rng = [(x["from"], x["to"]) for x in v["variants"]]
    assert rng == [(day(2), day(3)), (day(4), day(4)), (day(5), day(9))]               # dias 0-1: sem publicidade (base); 4: ambos; 5+: só espaço 2
    assert len({x["versionId"] for x in v["variants"]}) == 3 and all(len(x["sha256"]) == 64 for x in v["variants"])
    db.close()
