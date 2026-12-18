"""Validação e ajuste PROPORCIONAL de imagens no Portal (molduras e logos): transparência e original preservados, sem distorcer."""
import io

import pytest
from PIL import Image

from ad_helpers import P, frame_png, logo_bytes, mk_sponsor, upload
from app import frameimg


def _png(size, alpha=0):
    im = Image.new("RGBA", size, (20, 80, 160, 255))
    im.paste((0, 0, 0, alpha), (size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def _post(client, h, arena, data, fit="none", name="Moldura teste"):
    return client.post(f"{P}/frames", headers=h, data={"arenaId": arena, "name": name, "kind": "event", "fit": fit},
                       files={"file": ("m.png", data, "image/png")})


def test_fit_proportional_scales_and_keeps_alpha():
    out, info = frameimg.fit_proportional(_png((540, 960)))
    im = Image.open(io.BytesIO(out))
    assert im.size == (1080, 1920) and info["adjusted"] and info["upscaled"]
    assert im.convert("RGBA").getpixel((540, 960))[3] == 0          # janela continua transparente
    assert im.convert("RGBA").getpixel((5, 5))[3] == 255


def test_fit_proportional_noop_and_wrong_ratio():
    _, info = frameimg.fit_proportional(_png((1080, 1920)))
    assert info["adjusted"] is False
    with pytest.raises(Exception) as e:
        frameimg.fit_proportional(_png((1000, 1000)))
    assert getattr(e.value, "status_code", None) == 422


def test_upload_without_fit_keeps_strict_behaviour(client, world, H):
    r = _post(client, H("root"), world.A.id, _png((540, 960)))
    assert r.status_code == 201                                      # sem fit, a moldura segue sendo aceita como antes (não aplicável)
    assert (r.json()[0].get("current") or {}).get("hasOriginal") in (False, None)


def test_upload_fit_stores_original_and_exposes_it(client, world, H):
    root = H("root")
    src = _png((540, 960))
    r = _post(client, root, world.A.id, src, fit="proportional")
    assert r.status_code == 201, r.text
    f = r.json()[0]
    img = client.get(f"{P}/frames/{f['id']}/image", headers=root)
    assert Image.open(io.BytesIO(img.content)).size == (1080, 1920)
    orig = client.get(f"{P}/frames/{f['id']}/original", headers=root)
    assert orig.status_code == 200 and Image.open(io.BytesIO(orig.content)).size == (540, 960)


def test_upload_fit_rejects_wrong_ratio_and_zip(client, world, H):
    root = H("root")
    assert _post(client, root, world.A.id, _png((1000, 1000)), fit="proportional").status_code == 422
    assert _post(client, root, world.A.id, b"PK\x03\x04junk", fit="proportional").status_code == 422
    assert _post(client, root, world.A.id, _png((540, 960)), fit="banana").status_code == 422


def test_original_requires_global_admin(client, world, H):
    root = H("root")
    f = _post(client, root, world.A.id, frame_png(), fit="proportional").json()[0]
    assert client.get(f"{P}/frames/{f['id']}/original").status_code == 401
    for who in ("a_admin_arena", "a_op_arena", "a_user"):
        assert client.get(f"{P}/frames/{f['id']}/original", headers=H(who)).status_code in (401, 403)


def test_new_version_fit(client, world, H):
    root = H("root")
    f = _post(client, root, world.A.id, frame_png()).json()[0]
    r = client.post(f"{P}/frames/{f['id']}/versions", headers=root, data={"fit": "proportional"}, files={"file": ("m.png", _png((540, 960)), "image/png")})
    assert r.status_code in (200, 201), r.text
    o = client.get(f"{P}/frames/{f['id']}/original", headers=root)
    assert Image.open(io.BytesIO(o.content)).size == (540, 960)


def test_logo_oversized_refused_then_shrunk(client, world, H):
    root = H("root")
    s = mk_sponsor(client, root, world.A.id)
    big = logo_bytes("PNG", size=(5000, 1000))
    assert upload(client, root, s["id"], big).status_code == 422
    r = client.post(f"{P}/sponsors/{s['id']}/assets", headers=root, data={"fit": "proportional"}, files={"file": ("l.png", big, "image/png")})
    assert r.status_code == 201, r.text
    assert r.json()["shrunk"] is True and r.json()["width"] == 5000      # original preservado com suas dimensões
    n = client.get(f"{P}/sponsor-assets/{r.json()['id']}/image?kind=norm", headers=root)
    assert Image.open(io.BytesIO(n.content)).size == (4096, 819)
    o = client.get(f"{P}/sponsor-assets/{r.json()['id']}/image?kind=original", headers=root)
    assert Image.open(io.BytesIO(o.content)).size == (5000, 1000)


def test_logo_too_small_not_fixable(client, world, H):
    root = H("root")
    s = mk_sponsor(client, root, world.A.id)
    r = client.post(f"{P}/sponsors/{s['id']}/assets", headers=root, data={"fit": "proportional"},
                    files={"file": ("l.png", logo_bytes("PNG", size=(8, 8)), "image/png")})
    assert r.status_code == 422


# ------------------------------------------------------------------------------------------------ logos: contain proporcional e centralizado
from app import ad_compose


@pytest.mark.parametrize("size", [(300, 300), (800, 200), (200, 800)])
def test_logo_rect_contain_centered_no_distortion(size):
    g = {"x": 0, "y": 0, "w": 400, "h": 200, "padding": 8, "radius": 8}
    x, y, w, h = ad_compose.logo_rect(g, size[0], size[1], ad_compose.default_placement())
    assert abs(w / h - size[0] / size[1]) < 0.03                       # mesma proporção (arredondamento de pixel)
    assert x >= 8 and y >= 8 and x + w <= 392 and y + h <= 192          # dentro do espaço, respeitando o padding
    assert abs((x + w / 2) - 200) <= 1 and abs((y + h / 2) - 100) <= 1  # centralizada automaticamente


def test_trim_margins_option_removes_transparent_border_only_when_asked():
    im = Image.new("RGBA", (400, 200), (0, 0, 0, 0))
    im.paste((200, 30, 30, 255), (150, 50, 250, 150))
    assert ad_compose.trim_box(im, 8) == (150, 50, 250, 150)
    g = {"x": 0, "y": 0, "w": 400, "h": 200, "padding": 8, "radius": 8}
    buf = io.BytesIO(); im.save(buf, "PNG")
    off, _ = ad_compose.render_slot(g, {"fill": "#FFFFFF"}, buf.getvalue(), ad_compose.default_placement())
    on, _ = ad_compose.render_slot(g, {"fill": "#FFFFFF"}, buf.getvalue(), {**ad_compose.default_placement(), "trim": True})
    area = lambda l: sum(1 for p in l.getdata() if p[:3] == (200, 30, 30))
    assert area(on) > 2 * area(off)                                    # sem margens, a logo ocupa mais o espaço


def test_default_four_slots_layout_has_no_overlap_nor_window_invasion(client, world, H):
    """Reproduz o layout padrão do botão 'Criar os 4 espaços' do Portal e exige que o servidor o aceite."""
    root = H("root")
    f = _post(client, root, world.A.id, frame_png()).json()[0]
    W_, H_ = 1080, 1920
    win = client.get(f"{P}/frames/{f['id']}/ad-slots", headers=root).json()
    wv = win["window"]; gap = round(W_ * 0.02); w = round((W_ - gap * 5) / 4)
    below = wv["y"] + wv["h"] + gap; h = max(32, min(round(H_ * 0.08), H_ - below - gap))
    slots = [{"slot": n, "geometry": {"x": gap + (n - 1) * (w + gap), "y": min(below, H_ - h - gap), "w": w, "h": h, "padding": 8, "radius": 16},
              "appearance": {"fill": "#FFFFFF"}} for n in (1, 2, 3, 4)]
    r = client.put(f"{P}/frames/{f['id']}/ad-slots", headers=root, json={"expectedRevision": win["revision"], "slots": slots})
    assert r.status_code == 200, r.text
    for s in slots:                                                       # nenhuma sobreposição com a janela do vídeo
        g = s["geometry"]
        assert g["y"] >= wv["y"] + wv["h"] or g["x"] + g["w"] <= wv["x"] or g["x"] >= wv["x"] + wv["w"]
