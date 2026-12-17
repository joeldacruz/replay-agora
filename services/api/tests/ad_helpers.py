"""Helpers compartilhados pelos testes de publicidade (molduras sintéticas 1080×1920, logos, chamadas à API)."""
import io
from datetime import timedelta

from PIL import Image

from app import ad_rules

P = "/api/platform"
W, H = 1080, 1920
WINDOW = {"x": 40, "y": 320, "w": 1000, "h": 1180}
SLOT_GEOM = {1: {"x": 40, "y": 1600, "w": 240, "h": 200, "padding": 8, "radius": 16},
             2: {"x": 290, "y": 1600, "w": 240, "h": 200, "padding": 8, "radius": 16},
             3: {"x": 540, "y": 1600, "w": 240, "h": 200, "padding": 8, "radius": 16},
             4: {"x": 790, "y": 1600, "w": 240, "h": 200, "padding": 8, "radius": 16}}


def frame_png(size=(W, H), seed=0) -> bytes:
    im = Image.new("RGBA", size, (10 + seed, 60, 120, 255))
    sx, sy = size[0] / W, size[1] / H
    box = lambda g: (round(g["x"] * sx), round(g["y"] * sy), round((g["x"] + g["w"]) * sx), round((g["y"] + g["h"]) * sy))
    im.paste((0, 0, 0, 0), box(WINDOW))
    for g in SLOT_GEOM.values():
        im.paste((200, 200, 200, 255), box(g))                      # "ANUNCIE AQUI"
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def logo_bytes(fmt="PNG", size=(400, 200), color=(220, 30, 30)) -> bytes:
    im = Image.new("RGB", size, color)
    b = io.BytesIO()
    im.save(b, fmt)
    return b.getvalue()


def day(offset=0) -> str:
    return (ad_rules.today_sp() + timedelta(days=offset)).isoformat()


def mk_frame(client, h, arena_id, name="Natal", size=(W, H), seed=0):
    r = client.post(f"{P}/frames", headers=h, data={"arenaId": arena_id, "name": name, "kind": "event"},
                    files={"file": ("m.png", frame_png(size, seed), "image/png")})
    assert r.status_code == 201, r.text
    return r.json()[0]


def put_slots(client, h, frame_id, slots=None, **extra):
    cur = client.get(f"{P}/frames/{frame_id}/ad-slots", headers=h).json()
    body = {"expectedRevision": cur["revision"], "slots": [{"slot": n, "geometry": g, "appearance": {"fill": "#FFFFFF"}} for n, g in (slots or SLOT_GEOM).items()],
            **extra}
    return client.put(f"{P}/frames/{frame_id}/ad-slots", headers=h, json=body)


def mk_sponsor(client, h, arena_id, name="Aura Odontologia"):
    r = client.post(f"{P}/arenas/{arena_id}/sponsors", headers=h, json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def upload(client, h, sponsor_id, data=None, name="logo.png", mime="image/png"):
    return client.post(f"{P}/sponsors/{sponsor_id}/assets", headers=h, files={"file": (name, data if data is not None else logo_bytes(), mime)})


def mk_campaign(client, h, arena_id, sponsor_id, **kw):
    body = {"sponsorId": sponsor_id, "slot": 1, "courtIds": "all", "start": day(0), "end": day(30), **kw}
    return client.post(f"{P}/arenas/{arena_id}/sponsor-campaigns", headers=h, json=body)


def setup_ready(client, h, arena_id, name="Aura Odontologia"):
    """Patrocinador com logo + moldura mapeada. Retorna (sponsor, asset, frame)."""
    s = mk_sponsor(client, h, arena_id, name)
    a = upload(client, h, s["id"])
    assert a.status_code == 201, a.text
    f = mk_frame(client, h, arena_id)
    r = put_slots(client, h, f["id"])
    assert r.status_code == 200, r.text
    return s, a.json(), f
