"""Compositor determinístico de molduras derivadas: moldura-base (PNG RGBA) + campanhas vigentes -> PNG derivado.

* A moldura-base NUNCA é alterada. Só os pixels dentro dos espaços OCUPADOS mudam; todos os demais pixels (incluindo a janela
  transparente do vídeo) permanecem idênticos — a composição é verificada antes de ser devolvida.
* A logo é ajustada de forma PROPORCIONAL (sem deformar), nunca recolorida nem recortada automaticamente.
* Saída determinística (mesma entrada => mesmos bytes), sem metadados.
Só PIL + biblioteca padrão; sem acesso a banco/disco (o chamador fornece os bytes).
"""
from __future__ import annotations

import hashlib
import io
import json
import re

import PIL
from fastapi import HTTPException
from PIL import Image, ImageChops, ImageDraw, ImageOps, UnidentifiedImageError

from . import frameimg

COMPOSITOR_VERSION = 1
MAX_LOGO_BYTES = 5 * 1024 * 1024
MAX_LOGO_SIDE, MIN_LOGO_SIDE, MAX_LOGO_PIXELS = 4096, 16, 8_300_000
MIME = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}\Z")
SLOT_KEYS = {"x", "y", "w", "h", "padding", "radius"}
APPEARANCE_KEYS = {"fill"}
PLACEMENT_KEYS = {"scale", "dx", "dy", "trim", "trimTolerance", "background"}


def _bad(msg: str) -> HTTPException:
    return HTTPException(422, msg)


# ------------------------------------------------------------------------------------------------ logomarca
def sniff(data: bytes) -> str | None:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "PNG"
    if data[:3] == b"\xff\xd8\xff":
        return "JPEG"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    return None


MAX_SHRINK_PIXELS = 40_000_000     # teto de decodificação ao reduzir (proteção contra bomba de descompressão)


def load_logo(data: bytes, shrink: bool = False) -> dict:
    """Valida o CONTEÚDO real (nunca extensão/Content-Type): PNG, JPEG ou WEBP estático. Devolve o PNG normalizado (RGBA, sem
    metadados, orientação EXIF aplicada), dimensões do original e SHA-256 do original. SVG/GIF/animados/ícones são recusados."""
    if not data:
        raise _bad("arquivo vazio")
    if len(data) > MAX_LOGO_BYTES:
        raise _bad(f"logo excede {MAX_LOGO_BYTES // (1024 * 1024)} MB")
    fmt = sniff(data)
    if fmt is None:
        raise _bad("formato não aceito: envie PNG, JPEG ou WEBP")
    with frameimg._lock:
        old, Image.MAX_IMAGE_PIXELS = Image.MAX_IMAGE_PIXELS, (MAX_SHRINK_PIXELS if shrink else MAX_LOGO_PIXELS) + 1
        try:
            with Image.open(io.BytesIO(data)) as im:
                if im.format != fmt:
                    raise _bad("conteúdo não corresponde ao formato")
                w, h = im.size
                too_big = w > MAX_LOGO_SIDE or h > MAX_LOGO_SIDE or w * h > MAX_LOGO_PIXELS
                if w < MIN_LOGO_SIDE or h < MIN_LOGO_SIDE or (too_big and not shrink):
                    raise _bad(f"dimensões fora dos limites ({MIN_LOGO_SIDE}–{MAX_LOGO_SIDE} px por lado)")
                if getattr(im, "n_frames", 1) > 1 or getattr(im, "is_animated", False):
                    raise _bad("imagens animadas não são aceitas")
                im.verify()
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                im = ImageOps.exif_transpose(im) if fmt == "JPEG" else im
                rgba = im.convert("RGBA")
                if shrink and too_big:           # redução PROPORCIONAL (premultiplicada: preserva transparência); o original segue intacto
                    k = min(MAX_LOGO_SIDE / w, MAX_LOGO_SIDE / h, (MAX_LOGO_PIXELS / (w * h)) ** 0.5)
                    rgba = rgba.convert("RGBa").resize((max(MIN_LOGO_SIDE, int(w * k)), max(MIN_LOGO_SIDE, int(h * k))), Image.LANCZOS).convert("RGBA")
        except HTTPException:
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError, ValueError):
            raise _bad("imagem corrompida ou inválida") from None
        finally:
            Image.MAX_IMAGE_PIXELS = old
    out = io.BytesIO()
    rgba.save(out, "PNG", optimize=False, compress_level=6)
    norm = out.getvalue()
    return {"shrunk": bool(shrink and too_big), "norm_png": norm, "norm_sha256": hashlib.sha256(norm).hexdigest(), "width": w, "height": h, "mime": MIME[fmt],
            "sha256": hashlib.sha256(data).hexdigest()}


# ------------------------------------------------------------------------------------------------ validação de geometria
def default_placement() -> dict:
    return {"scale": 1.0, "dx": 0.0, "dy": 0.0, "trim": False, "trimTolerance": 8, "background": None}


def _num(v, lo, hi, name):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise _bad(f"{name} inválido")
    if not lo <= float(v) <= hi:
        raise _bad(f"{name} deve estar entre {lo} e {hi}")
    return float(v)


def validate_placement(p: dict | None) -> dict:
    p = p or {}
    if not isinstance(p, dict) or set(p) - PLACEMENT_KEYS:
        raise _bad("ajuste da logo inválido")
    out = {**default_placement(), **p}
    out["scale"] = _num(out["scale"], 0.2, 1.0, "escala")
    out["dx"] = _num(out["dx"], -0.5, 0.5, "deslocamento horizontal")
    out["dy"] = _num(out["dy"], -0.5, 0.5, "deslocamento vertical")
    if type(out["trim"]) is not bool:
        raise _bad("recorte inválido")
    out["trimTolerance"] = int(_num(out["trimTolerance"], 0, 64, "tolerância do recorte"))
    if out["background"] is not None and not (isinstance(out["background"], str) and COLOR_RE.match(out["background"])):
        raise _bad("cor de fundo inválida (#RRGGBB)")
    return out


def validate_slot(geom: dict, appearance: dict | None, fw: int, fh: int, window: dict | None) -> tuple[dict, dict]:
    """Coordenadas em px da própria imagem da moldura (resolução de referência = fw×fh)."""
    if not isinstance(geom, dict) or set(geom) - SLOT_KEYS or not {"x", "y", "w", "h"} <= set(geom):
        raise _bad("geometria do espaço inválida")
    g = {k: int(_num(geom.get(k, 0), 0, 8192, k)) for k in ("x", "y", "w", "h", "padding", "radius")}
    if g["w"] < 32 or g["h"] < 32 or g["x"] + g["w"] > fw or g["y"] + g["h"] > fh:
        raise _bad("o espaço precisa ter pelo menos 32 px e ficar dentro da imagem da moldura")
    if g["padding"] * 2 >= min(g["w"], g["h"]) or g["radius"] * 2 > min(g["w"], g["h"]):
        raise _bad("margem interna ou raio dos cantos grandes demais para o espaço")
    if window and not (g["x"] + g["w"] <= window["x"] or window["x"] + window["w"] <= g["x"]
                       or g["y"] + g["h"] <= window["y"] or window["y"] + window["h"] <= g["y"]):
        raise _bad("o espaço não pode invadir a janela do vídeo")
    a = appearance or {}
    if not isinstance(a, dict) or set(a) - APPEARANCE_KEYS:
        raise _bad("aparência do espaço inválida")
    fill = a.get("fill", "#FFFFFF")
    if not (isinstance(fill, str) and COLOR_RE.match(fill)):
        raise _bad("cor do espaço inválida (#RRGGBB)")
    return g, {"fill": fill.upper()}


def slots_overlap(a: dict, b: dict) -> bool:
    return not (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"] or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])


def scale_slot(g: dict, from_size: tuple[int, int], to_size: tuple[int, int]) -> dict:
    """Reaproveita um mapa de outra resolução proporcionalmente (compatibilidade de dimensões)."""
    sx, sy = to_size[0] / from_size[0], to_size[1] / from_size[1]
    return {"x": round(g["x"] * sx), "y": round(g["y"] * sy), "w": round(g["w"] * sx), "h": round(g["h"] * sy),
            "padding": round(g["padding"] * min(sx, sy)), "radius": round(g["radius"] * min(sx, sy))}


# ------------------------------------------------------------------------------------------------ composição
def trim_box(img: Image.Image, tol: int) -> tuple[int, int, int, int] | None:
    """Caixa do conteúdo sem margens externas transparentes ou de cor uniforme (igual ao canto). Reversível: só calcula a caixa."""
    rgba = img.convert("RGBA")
    alpha = rgba.getchannel("A")
    if alpha.getextrema()[0] < 250:
        box = alpha.point(lambda a: 255 if a > tol else 0).getbbox()
    else:
        corner = rgba.getpixel((0, 0))[:3]
        diff = ImageChops.difference(rgba.convert("RGB"), Image.new("RGB", rgba.size, corner)).convert("L")
        box = diff.point(lambda d: 255 if d > tol else 0).getbbox()
    if not box:
        return None
    if (box[2] - box[0]) * (box[3] - box[1]) < 0.10 * rgba.width * rgba.height:    # recorte exagerado: ignora (preserva a logo)
        return None
    return box


def logo_rect(g: dict, lw: int, lh: int, pl: dict) -> tuple[int, int, int, int]:
    """(x, y, w, h) da logo DENTRO do espaço (coordenadas relativas ao canto do espaço). Contain proporcional * escala."""
    iw, ih = g["w"] - 2 * g["padding"], g["h"] - 2 * g["padding"]
    k = min(iw / lw, ih / lh) * pl["scale"]
    w, h = max(1, round(lw * k)), max(1, round(lh * k))
    x = g["padding"] + round((iw - w) / 2 + pl["dx"] * iw)
    y = g["padding"] + round((ih - h) / 2 + pl["dy"] * ih)
    x = min(max(x, g["padding"]), g["padding"] + iw - w)
    y = min(max(y, g["padding"]), g["padding"] + ih - h)
    return x, y, w, h


def render_slot(g: dict, appearance: dict, logo_png: bytes, placement: dict) -> tuple[Image.Image, Image.Image]:
    pl = validate_placement(placement)
    fill = pl["background"] or appearance["fill"]
    layer = Image.new("RGBA", (g["w"], g["h"]), fill)
    with Image.open(io.BytesIO(logo_png)) as raw:
        logo = raw.convert("RGBA")
    if pl["trim"]:
        box = trim_box(logo, pl["trimTolerance"])
        if box:
            logo = logo.crop(box)
    x, y, w, h = logo_rect(g, logo.width, logo.height, pl)
    scaled = logo.resize((w, h), Image.LANCZOS)
    layer.alpha_composite(scaled, (x, y))
    mask = Image.new("L", (g["w"], g["h"]), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, g["w"] - 1, g["h"] - 1), radius=g["radius"], fill=255)
    return layer, mask


def compose_frame(base_png: bytes, slots: list[dict], window: dict | None = None) -> bytes:
    """slots: [{slot, geometry, appearance, logo_png, placement}] — SÓ os espaços ocupados. Devolve PNG derivado verificado."""
    with Image.open(io.BytesIO(base_png)) as im:
        base = im.convert("RGBA")
    out = base.copy()
    rects = []
    for s in sorted(slots, key=lambda s: s["slot"]):
        g, ap = validate_slot(s["geometry"], s["appearance"], base.width, base.height, window)
        layer, mask = render_slot(g, ap, s["logo_png"], s["placement"])
        out.paste(layer, (g["x"], g["y"]), mask)
        rects.append(g)
    verify_composition(base, out, rects, window)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=False, compress_level=6)
    return buf.getvalue()


def verify_composition(base: Image.Image, out: Image.Image, rects: list[dict], window: dict | None) -> None:
    """Nada muda fora dos espaços ocupados; a janela do vídeo mantém EXATAMENTE a transparência original; dimensões idênticas."""
    if out.size != base.size or out.mode != "RGBA":
        raise _bad("composição com dimensões ou modo inesperados")
    bands = ImageChops.difference(base, out).split()
    diff = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), ImageChops.lighter(bands[2], bands[3]))
    inside = Image.new("L", base.size, 0)
    d = ImageDraw.Draw(inside)
    for g in rects:
        d.rectangle((g["x"], g["y"], g["x"] + g["w"] - 1, g["y"] + g["h"] - 1), fill=255)
    if ImageChops.subtract(diff, inside).getbbox() is not None:
        raise _bad("a composição alterou pixels fora dos espaços publicitários")
    if window:
        box = (window["x"], window["y"], window["x"] + window["w"], window["y"] + window["h"])
        if ImageChops.difference(base.crop(box).getchannel("A"), out.crop(box).getchannel("A")).getbbox() is not None:
            raise _bad("a composição alterou a transparência da janela do vídeo")


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def cache_key(base_sha256: str, court_id: str, slots: list[dict]) -> str:
    """slots: [{slot, geometry, appearance, campaign_id, campaign_revision, logo_sha256, placement}] (só os ocupados)."""
    material = {"v": COMPOSITOR_VERSION, "pil": PIL.__version__.split(".")[0], "base": base_sha256, "court": court_id,
                "slots": sorted(slots, key=lambda s: s["slot"])}
    return hashlib.sha256(canonical(material).encode()).hexdigest()
